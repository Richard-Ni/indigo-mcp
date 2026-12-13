"""Single capture-and-solve operation using the agent's configured exposure."""

import asyncio
import json
import math
from contextlib import aclosing
from weakref import WeakValueDictionary

from .protocol import Property

PROCESS = 'AGENT_START_PROCESS'
WCS = 'AGENT_PLATESOLVER_WCS'
_locks = WeakValueDictionary()


def solution(prop):
    fields = {'RA': 'ra_hours', 'DEC': 'dec_deg', 'EPOCH': 'epoch_year',
              'WIDTH': 'width_deg', 'HEIGHT': 'height_deg', 'ANGLE': 'angle_deg'}
    result = {}
    for key, label in fields.items():
        item = prop.get_item(key)
        if not item or type(item.value) not in (float, int) or not math.isfinite(item.value):
            raise ValueError(f'Invalid WCS: {key}')
        result[label] = item.value
    if not (0 <= result['ra_hours'] < 24 and -90 <= result['dec_deg'] <= 90
            and 0 < result['width_deg'] <= 360 and 0 < result['height_deg'] <= 180
            and result['epoch_year'] in (0, 2000)):
        raise ValueError('Invalid WCS geometry or epoch')
    result['epoch'] = 'JNow' if result['epoch_year'] == 0 else 'J2000'
    return result


async def plate_solve(client, args, *, timing=None):
    agent = args.get('device', 'Plate Solve Agent')
    timeout = args.get('timeout', 180)
    if type(timeout) not in (int, float) or not 0 < timeout <= 900:
        raise ValueError('timeout must be in (0, 900] seconds')
    lock = _locks.setdefault((client.host, client.port, agent), asyncio.Lock())
    if lock.locked():
        raise RuntimeError(f'{agent} is busy')

    async def read(device, name, optional=False):
        props = await client.request_and_collect(device=device, prop_name=name, collect_timeout=1.5)
        if not props:
            if optional:
                return {}
            raise RuntimeError(f'{device}.{name} unavailable')
        p = props[-1]
        # A prior failed solve can leave the solver's idle vectors in Alert.
        if p.state.value == 'Busy' or (p.state.value == 'Alert' and not (device == agent and name in (WCS, PROCESS))):
            raise RuntimeError(f'{device}.{name}: {p.state.value}')
        return {i.name: i.value for i in p.items}

    async with lock:
        related = await read(agent, 'FILTER_RELATED_AGENT_LIST')
        sources = [k for k,v in related.items() if v and k.startswith(('Imager Agent', 'Guider Agent'))]
        if len(sources) != 1 or not sources[0].startswith('Imager Agent'):
            raise RuntimeError('Select exactly one related Imager Agent as image source')
        imager = sources[0]
        selected = await read(imager, 'FILTER_CCD_LIST')
        cameras = [k for k,v in selected.items() if v and k != 'NONE']
        if len(cameras) != 1 or selected.get('NONE'):
            raise RuntimeError('No unique main camera selected')
        camera = cameras[0]
        if not (await read(camera, 'CONNECTION')).get('CONNECTED'):
            raise RuntimeError(f'{camera} disconnected')
        if any((await read(imager, PROCESS)).values()):
            raise RuntimeError(f'{imager} is busy')
        await read(camera, 'CCD_EXPOSURE')
        await read(camera, 'CCD_STREAMING', optional=True)
        await read(agent, WCS)
        ctrl = await read(agent, PROCESS)
        if 'SOLVE' not in ctrl or any(ctrl.values()):
            raise RuntimeError(f'{agent} busy or SOLVE unavailable')
        if timing is not None:
            await timing.prepare(client, imager, camera)

        async def observe():
            started = computing = False
            result = None
            # getProperties preflight subscribed this TCP connection. Updates
            # arriving during the write are retained in the TCP receive buffer.
            async with aclosing(client.listen(timeout=timeout)) as events:
                await client.set_switch(agent, PROCESS, {'SOLVE': True})
                async for p in events:
                    if not isinstance(p, Property):
                        continue
                    if timing is not None:
                        timing.observe(p, started)
                    if p.is_definition or p.device != agent or p.name not in (PROCESS, WCS):
                        continue
                    state = p.state.value
                    if state == 'Alert':
                        raise RuntimeError(f'{p.name} Alert: {p.message or "solve failed"}')
                    if p.name == PROCESS and state == 'Busy':
                        selected_op = [i.name for i in p.items if i.value]
                        if selected_op != ['SOLVE']:
                            raise RuntimeError('Conflicting solver operation')
                        started = True
                    elif started and p.name == WCS and state == 'Busy':
                        computing, result = True, None
                    elif computing and p.name == WCS and state == 'Ok':
                        result = solution(p)
                    elif started and p.name == PROCESS and state == 'Ok':
                        if result is None:
                            raise RuntimeError('Solve completed without fresh WCS')
                        if timing is not None:
                            result.update(timing.result())
                        return json.dumps(result)
            raise RuntimeError('Timeout or connection closed before solve completed; no retry')

        try:
            return await asyncio.wait_for(observe(), timeout)
        except asyncio.TimeoutError as exc:
            raise RuntimeError('Solve timed out; device may still be running; no retry') from exc
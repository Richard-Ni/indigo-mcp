"""Hardware acquisition for a polar measurement. No park or recovery actions."""

import asyncio
import json
from contextlib import aclosing
from datetime import datetime, timedelta, timezone

from .plate_solve import PROCESS, WCS, plate_solve
from .protocol import Property
from .visibility import number

MOUNT_AGENT = 'Mount Agent'
IMAGER = 'Imager Agent'
SOLVER = 'Plate Solve Agent'
EQ = 'MOUNT_EQUATORIAL_COORDINATES'
MODE = 'MOUNT_ON_COORDINATES_SET'


def _items(p):
    return {i.name: i.value for i in p.items}


def _on(items):
    return {key for key, value in items.items() if value is True}


def _selected(items):
    on = _on(items)
    if items.get('NONE') is not False or len(on) != 1:
        raise RuntimeError('No unique equipment selection')
    return on.pop()


def _coords(items):
    ra = number(items.get('RA'), 'RA', 0, 24)
    if ra == 24:
        raise ValueError('RA must be less than 24 hours')
    return ra, number(items.get('DEC'), 'DEC', -90, 90)


async def preflight(client):
    """Read-only snapshot. Require positive evidence of safe operating state."""
    return await _snapshot(client)


async def _snapshot(client, *, require_one_second=False, target=None):
    props = {(p.device, p.name): p for p in await client.request_and_collect(collect_timeout=1.5)}

    async def lookup(dev, name):
        key = dev, name
        if key not in props:
            rows = await client.request_and_collect(device=dev, prop_name=name, collect_timeout=3)
            props[key] = next((p for p in reversed(rows) if (p.device, p.name) == key), None)
        return props[key]

    async def read(dev, name, idle=False):
        p = await lookup(dev, name)
        if p is None:
            raise RuntimeError(f'{dev}.{name}: no response to targeted query within 3s')
        if p.state.value not in (('Idle', 'Ok') if idle else ('Ok',)):
            raise RuntimeError(f'{dev}.{name}: state={p.state.value}')
        if not p.items:
            raise RuntimeError(f'{dev}.{name}: empty property')
        return _items(p)

    mount = _selected(await read(MOUNT_AGENT, 'FILTER_MOUNT_LIST'))
    epoch = (await read(mount, 'MOUNT_EPOCH', idle=True)).get('EPOCH')
    if type(epoch) not in (int, float) or epoch != 0:
        raise RuntimeError('Polar survey requires MOUNT_EPOCH.EPOCH=0 (JNow)')
    camera = _selected(await read(IMAGER, 'FILTER_CCD_LIST'))
    related = _on(await read(SOLVER, 'FILTER_RELATED_AGENT_LIST'))
    if {d for d in related if d.startswith(('Imager Agent', 'Guider Agent'))} != {IMAGER}:
        raise RuntimeError('Solver source must be the selected Imager Agent')
    for dev in (mount, camera):
        conn = await read(dev, 'CONNECTION')
        if conn.get('CONNECTED') is not True or conn.get('DISCONNECTED') is not False:
            raise RuntimeError(f'{dev} not connected')
    for dev in (mount, MOUNT_AGENT):
        park = await read(dev, 'MOUNT_PARK')
        if park.get('UNPARKED') is not True or park.get('PARKED') is not False:
            raise RuntimeError(f'{dev} not unparked')
        if _on(await read(dev, MODE)) != {'TRACK'}:
            raise RuntimeError(f'{dev} not in TRACK mode')
        coords = _coords(await read(dev, EQ))
        if target is not None:
            _at_target(coords, target)
    for dev in (IMAGER, 'Guider Agent', MOUNT_AGENT, SOLVER):
        if dev == MOUNT_AGENT and getattr(client, 'polar_allow_prior_alert', False) is True:
            old = await lookup(dev, PROCESS)
            if old and old.state.value == 'Alert' and _items(old) == {'SLEW':False,'SYNC':False}:
                continue
        if dev == SOLVER:
            old = await lookup(dev, PROCESS)
            # A failed solve leaves the solver flag in Alert with nothing running.
            if old and old.state.value == 'Alert' and not any(_items(old).values()):
                continue
        if any((await read(dev, PROCESS, idle=True)).values()):
            raise RuntimeError(f'{dev} process active')
    if await lookup('Scripting Agent', 'SEQUENCE_STATE') is not None:
        await read('Scripting Agent', 'SEQUENCE_STATE', idle=True)
    else:
        run = json.loads((await read('Scripting Agent','SEQUENCE_RUN_STATE'))['DATA'])
        if not run.get('finished_at') or run.get('status') not in ('succeeded','failed','cancelled'):
            raise RuntimeError('Sequence not confirmed finished')
    await read(camera, 'CCD_EXPOSURE', idle=True)
    if await lookup(camera, 'CCD_STREAMING') is not None:
        await read(camera, 'CCD_STREAMING', idle=True)
    wcs_prop = await lookup(SOLVER, WCS)
    if wcs_prop is None or wcs_prop.state.value != 'Alert':
        await read(SOLVER, WCS, idle=True)
    if require_one_second:
        _one_second((await read(SOLVER, 'AGENT_PLATESOLVER_EXPOSURE')).get('EXPOSURE'))
    geo = await read(mount, 'GEOGRAPHIC_COORDINATES')
    lat = number(geo.get('LATITUDE'), 'latitude', -90, 90)
    lon = number(geo.get('LONGITUDE'), 'longitude', -180, 360)
    return dict(mount=mount, camera=camera, latitude_deg=lat, longitude_deg=(lon + 180) % 360 - 180)


def _at_target(coords, target):
    # Compare both axes (including RA wrap), not the requested target fields.
    delta_ra = (coords[0] - target[0] + 12) % 24 - 12
    if abs(15 * delta_ra) > 0.1 or abs(coords[1] - target[1]) > 0.1:
        raise RuntimeError('Mount coordinate readback outside 0.1 degree tolerance')


def _same_site(actual, site):
    if any(v != site[k] for k, v in actual.items()):
        raise RuntimeError('Equipment selection or site changed')


async def ensure_tracking(client, site):
    """A GOTO only keeps tracking when it was on before: turn sidereal tracking on.

    Without tracking the mount stands still, the reported coordinates drift at
    the sidereal rate and a one second exposure trails its stars.
    """
    mount = site['mount']
    rows = await client.request_and_collect(device=mount, prop_name='MOUNT_TRACKING', collect_timeout=3)
    if not rows:
        raise RuntimeError(f'{mount}.MOUNT_TRACKING: no response')
    prop = rows[-1]
    items = _items(prop)
    if prop.state.value == 'Ok' and items.get('ON') is True:
        return
    await client.set_switch(mount, 'MOUNT_TRACKING', {'ON': True})
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 15
    while loop.time() < deadline:
        await asyncio.sleep(1)
        rows = await client.request_and_collect(device=mount, prop_name='MOUNT_TRACKING', collect_timeout=3)
        if not rows:
            continue
        prop = rows[-1]
        if prop.state.value == 'Ok' and _items(prop).get('ON') is True:
            return
    raise RuntimeError('Mount tracking did not turn on')


def _guard_selection(p, site):
    expected = {(MOUNT_AGENT, 'FILTER_MOUNT_LIST'): site['mount'],
                (IMAGER, 'FILTER_CCD_LIST'): site['camera']}.get((p.device, p.name))
    if expected and (p.state.value != 'Ok' or _selected(_items(p)) != expected):
        raise RuntimeError('Equipment selection changed')
    if p.device == SOLVER and p.name == 'FILTER_RELATED_AGENT_LIST':
        sources = {d for d in _on(_items(p)) if d.startswith(('Imager Agent', 'Guider Agent'))}
        if p.state.value != 'Ok' or sources != {IMAGER}:
            raise RuntimeError('Solver image source changed')


async def slew_settle(client, site, ra_hours, dec_deg):
    target = _coords({'RA': ra_hours, 'DEC': dec_deg})
    _same_site(await preflight(client), site)
    mount = site['mount']

    async def move():
        busy = False
        async with aclosing(client.listen(timeout=180)) as events:
            await client.set_number(MOUNT_AGENT, EQ, {'RA': ra_hours, 'DEC': dec_deg})
            async for p in events:
                if not isinstance(p, Property):
                    continue
                _guard_selection(p, site)
                if p.device == MOUNT_AGENT and p.name == PROCESS and not p.is_definition and p.state.value == 'Alert':
                    raise RuntimeError('New Mount Agent process Alert during slew')
                if p.device not in (mount, MOUNT_AGENT):
                    continue
                if p.name == MODE and (p.state.value != 'Ok' or _on(_items(p)) != {'TRACK'}):
                    raise RuntimeError('TRACK mode lost during slew')
                if p.name != EQ or p.is_definition:
                    continue
                if p.state.value == 'Alert':
                    raise RuntimeError('Mount slew Alert')
                if p.device == mount:
                    if p.state.value == 'Busy':
                        busy = True
                    elif busy and p.state.value == 'Ok':
                        _at_target(_coords(_items(p)), target)
                        break
            else:
                raise RuntimeError('No physical slew completion; no retry')
        await ensure_tracking(client, site)
        # Fresh agent and physical position after a quiet interval.
        await asyncio.sleep(1)
        _same_site(await _snapshot(client, target=target), site)
        return datetime.now(timezone.utc)

    return await asyncio.wait_for(move(), timeout=180)


def _one_second(value):
    if type(value) not in (int, float) or value != 1:
        raise RuntimeError('Expected a full one-second exposure')


class _ExposureTiming:
    def __init__(self, site):
        self.site = site
        self.mid: datetime | None = None
        self.remaining = 1.0
        self.complete = False

    async def prepare(self, client, imager, camera):
        if (imager, camera) != (IMAGER, self.site['camera']):
            raise RuntimeError('Solver equipment changed')
        _same_site(await _snapshot(client, require_one_second=True), self.site)

    def observe(self, p, started):
        _guard_selection(p, self.site)
        if (started and not p.is_definition and p.device == SOLVER and p.name == WCS
                and p.state.value == 'Ok' and not self.complete):
            raise RuntimeError('WCS arrived before physical exposure completion')
        if p.device == SOLVER and p.name == 'AGENT_PLATESOLVER_EXPOSURE':
            if p.state.value != 'Ok':
                raise RuntimeError('Solver exposure setting changed')
            _one_second(_items(p).get('EXPOSURE'))
        if p.device != self.site['camera'] or p.name != 'CCD_EXPOSURE' or p.is_definition:
            return
        item = p.get_item('EXPOSURE')
        value = item.value if item else None
        if not started or self.complete:
            raise RuntimeError('Exposure outside solver operation or duplicate exposure')
        if p.state.value == 'Busy':
            if item and item.target is not None:
                _one_second(item.target)
            if isinstance(value, bool) or not isinstance(value, (float, int)):
                raise RuntimeError('Missing exposure countdown')
            if self.mid is None:
                _one_second(value)
                self.mid = datetime.now(timezone.utc) + timedelta(seconds=.5)
            elif not 0 <= value <= self.remaining:
                raise RuntimeError('Ambiguous exposure countdown')
            self.remaining = value
        elif p.state.value == 'Ok' and self.mid is not None and type(value) in (float, int) and value == 0:
            self.complete = True
        else:
            raise RuntimeError('Unconfirmed physical exposure')

    def result(self):
        if not self.complete or self.mid is None:
            raise RuntimeError('No complete, timed exposure for this solve')
        return dict(exposure_mid_utc=self.mid.isoformat(),
                    timing_source='estimate: physical CCD_EXPOSURE first full Busy receipt UTC + 0.5 s')


async def solve_one(client, site):
    result = json.loads(await plate_solve(client, {}, timing=_ExposureTiming(site)))
    return {k: result[k] for k in ('ra_hours', 'dec_deg', 'epoch', 'exposure_mid_utc', 'timing_source')}
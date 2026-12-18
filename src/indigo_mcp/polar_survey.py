"""Plan or execute a bounded three-ring polar-axis survey."""

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from .polar_capture import preflight, slew_settle, solve_one
from .polar_math import fit, mechanical_hadec, plan, target_j2000
from .visibility import number, sky_visibility

SOLVER = 'Plate Solve Agent'
EXPOSURE = 'AGENT_PLATESOLVER_EXPOSURE'
SOLVE_RETRIES = 2
RETRY_DELAY = 5.0
_active = set()


async def read(client, device, name):
    props = await client.request_and_collect(device=device, prop_name=name, collect_timeout=1)
    if not props:
        raise RuntimeError(f'{device}.{name} missing')
    p = props[-1]
    return p.state.value, {i.name: i.value for i in p.items}


async def link_alive(client):
    try:
        rows = await client.request_and_collect(device='Mount Agent', prop_name='FILTER_MOUNT_LIST',
                                                collect_timeout=2.5)
    except Exception:
        return False
    return bool(rows)


async def reconnect(client, timeout=1800.0, delay=5.0):
    """Reopen a dropped link and wait until the server answers again."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            await client.disconnect()
        except Exception:
            pass
        try:
            await client.connect()
            if await link_alive(client):
                return
        except Exception:
            pass
        if loop.time() >= deadline:
            raise RuntimeError('Reconnect failed within timeout')
        await asyncio.sleep(delay)


async def wait_settled(client, site, timeout=900.0):
    """After a reconnect the mount may still be slewing: wait for Ok."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        try:
            states = []
            for device in (site['mount'], 'Mount Agent'):
                rows = await client.request_and_collect(device=device,
                                                        prop_name='MOUNT_EQUATORIAL_COORDINATES',
                                                        collect_timeout=2)
                if rows:
                    states.append(rows[-1].state.value)
            if states and all(state == 'Ok' for state in states):
                return
        except Exception:
            pass
        if loop.time() >= deadline:
            raise RuntimeError('Mount did not settle after reconnect')
        await asyncio.sleep(3)


async def solver_exposure(client, value=None):
    if value is not None:
        await client.set_number(SOLVER, EXPOSURE, {'EXPOSURE':value})
    state, values = await read(client, SOLVER, EXPOSURE)
    seconds = values.get('EXPOSURE')
    if state != 'Ok' or not isinstance(seconds, (float,int)) or not seconds > 0:
        raise RuntimeError('Cannot verify solver exposure')
    if value is not None and seconds != value:
        raise RuntimeError('Solver exposure readback mismatch')
    return seconds


async def park_verify(client, site):
    mount = site['mount']
    state, devices = await read(client, 'Mount Agent', 'FILTER_MOUNT_LIST')
    if state != 'Ok' or not devices.get(mount):
        raise RuntimeError('Mount selection changed; no park sent')
    for device in (SOLVER, 'Imager Agent', 'Guider Agent', 'Mount Agent'):
        state, values = await read(client, device, 'AGENT_START_PROCESS')
        if state == 'Busy' or any(values.values()):
            raise RuntimeError(f'{device} still active; no park sent')
    for device, name in [(mount,'MOUNT_EQUATORIAL_COORDINATES'),(site['camera'],'CCD_EXPOSURE')]:
        state, _ = await read(client, device, name)
        if state not in ('Idle','Ok'):
            raise RuntimeError(f'{device}.{name} not idle; no park sent')
    state, items = await read(client, mount, 'MOUNT_PARK')
    if state == 'Ok' and items.get('UNPARKED'):
        await client.set_switch('Mount Agent', 'MOUNT_PARK', {'PARKED':True})
    async def wait():
        while True:
            parks = [await read(client,d,'MOUNT_PARK') for d in ('Mount Agent',mount)]
            if any(s=='Alert' for s,_ in parks):
                raise RuntimeError('Park rejected')
            if all(s=='Ok' and v.get('PARKED') is True for s,v in parks):
                s,v = await read(client,mount,'MOUNT_TRACKING')
                if s=='Ok' and v.get('OFF') is True:
                    return
            await asyncio.sleep(2)
    await asyncio.wait_for(wait(), 300)


async def survey(client, args):
    location = json.loads(await sky_visibility(client, {}))
    lat, lon = location['latitude_deg'], location['longitude_east_deg']
    points = plan(lat)
    if args.get('execute') is not True:
        return json.dumps({'mode':'preview','mount':location['mount'],'latitude_deg':lat,
                           'longitude_east_deg':lon,'points':points,'exposure_s':1})
    pressure = number(args.get('pressure_hpa'), 'station pressure_hpa', 100, 1100)
    temp = number(args.get('temp_c'), 'ambient temp_c', -80, 60)
    key = client.host,client.port
    if key in _active:
        raise RuntimeError('Polar survey already active on this endpoint')
    _active.add(key)
    try:
        return await acquire(client,location,points,pressure,temp)
    finally:
        _active.discard(key)


async def acquire(client, location, points, pressure, temp):
    site = await preflight(client)
    lat, lon = site['latitude_deg'], site['longitude_deg']
    if site['mount'] != location['mount'] or abs(lat-location['latitude_deg'])>1e-5 or abs((lon-location['longitude_east_deg']+180)%360-180)>1e-5:
        raise RuntimeError('Mount or location changed since planning')
    original = await solver_exposure(client)
    folder = Path(os.environ.get('XDG_STATE_HOME', Path.home()/'.local/state'))/'indigo-mcp'/'polar'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder/(uuid4().hex+'.json')
    samples = []
    report: dict[str, Any] = dict(status='running',file=str(path),site=site,pressure_hpa=pressure,temp_c=temp,
                  exposure_s=1,points=points,samples=samples,park_verified=False,cleanup_errors=[])
    report['interpretation'] = ('Effective pointing axis. A pointing model, DEC compensation, '
                                'pier flips, cone error or flexure can bias a mechanical-axis estimate.')

    def save():
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(report,indent=2,allow_nan=False),encoding='utf-8')
        tmp.replace(path)

    save()
    moved = False

    async def capture_point(point):
        nonlocal moved
        current = await preflight(client)
        if any(current[k] != site[k] for k in ('mount','camera','latitude_deg','longitude_deg')):
            raise RuntimeError('Equipment or site changed mid-survey')
        when = datetime.now(timezone.utc)
        ra,dec = target_j2000(lat,lon,when,point['ha_hours'],point['ring_dec_deg'])
        moved = True
        settled = await slew_settle(client,site,ra,dec)
        side_props = await client.request_and_collect(device=site['mount'],prop_name='MOUNT_SIDE_OF_PIER',collect_timeout=1)
        side = None
        if side_props and side_props[-1].state.value == 'Ok':
            sides = [i.name for i in side_props[-1].items if i.value is True]
            side = sides[0] if len(sides)==1 else None
        wcs = await solve_one(client,site)
        if wcs['epoch'] != 'J2000':
            raise RuntimeError('J2000 WCS required')
        mid = datetime.fromisoformat(wcs['exposure_mid_utc'].replace('Z','+00:00'))
        if mid.tzinfo is None or mid < settled:
            raise RuntimeError('Exposure time missing or before settle')
        return dict(ring_dec_deg=point['ring_dec_deg'], planned_ha_hours=point['ha_hours'],
                    goto_j2000=[ra,dec],goto_utc=when.isoformat(),settled_utc=settled.isoformat(),
                    pier_side_at_settle=side,wcs=wcs)

    try:
        if original != 1:
            await solver_exposure(client, 1)
        for idx,point in enumerate(points):
            report['point_index'] = idx + 1
            save()
            attempts = 0
            while True:
                try:
                    samples.append(await capture_point(point))
                    save()
                    break
                except Exception as exc:
                    text = f'{type(exc).__name__}: {exc}'
                    if not await link_alive(client):
                        report.setdefault('reconnects', []).append(dict(
                            point_index=idx + 1, at=datetime.now(timezone.utc).isoformat(),
                            error=text, phase='capture'))
                        save()
                        await reconnect(client)
                        await wait_settled(client, site)
                        continue
                    if 'AGENT_PLATESOLVER_WCS Alert' in text and attempts < SOLVE_RETRIES:
                        attempts += 1
                        report.setdefault('solve_retries', []).append(dict(
                            point_index=idx + 1, attempt=attempts,
                            at=datetime.now(timezone.utc).isoformat(), error=text))
                        save()
                        await asyncio.sleep(RETRY_DELAY)
                        continue
                    raise
        report['status'] = 'awaiting_park'
        save()
    except Exception as exc:
        report.update(status='failed',error=f'{type(exc).__name__}: {exc}')
    except asyncio.CancelledError:
        report.update(status='cancelled')
        raise
    finally:
        if not await link_alive(client):
            try:
                await reconnect(client)
                await wait_settled(client, site)
                report.setdefault('reconnects', []).append(dict(
                    at=datetime.now(timezone.utc).isoformat(), phase='cleanup'))
                save()
            except Exception as exc:
                report['cleanup_errors'].append(f'reconnect: {exc!r}')
        try:
            if original != 1:
                state,values = await read(client,SOLVER,'AGENT_START_PROCESS')
                if state=='Busy' or any(values.values()):
                    raise RuntimeError('Solver still active; exposure not restored')
                await solver_exposure(client,original)
        except Exception as exc:
            report['cleanup_errors'].append(f'exposure: {exc!r}')
        if moved:
            try:
                await park_verify(client,site)
                report['park_verified'] = True
            except Exception as exc:
                if await link_alive(client):
                    report['cleanup_errors'].append(f'park: {exc!r}')
                else:
                    try:
                        await reconnect(client)
                        await wait_settled(client, site)
                        await park_verify(client,site)
                        report['park_verified'] = True
                        report['reconnects'].append(dict(
                            at=datetime.now(timezone.utc).isoformat(), phase='park'))
                    except Exception as again:
                        report['cleanup_errors'].append(f'park: {again!r}')
        if report['cleanup_errors'] and report['status']=='awaiting_park':
            report['status'] = 'cleanup_incomplete'
        save()
    if report['status']=='awaiting_park' and report['park_verified']:
        if pressure is None or temp is None:
            report['status'] = 'awaiting_weather'
            save()
            return json.dumps(report,allow_nan=False)
        try:
            for row in samples:
                wcs = row['wcs']
                mid = datetime.fromisoformat(wcs['exposure_mid_utc'].replace('Z','+00:00'))
                row['ha_hours'], row['dec_deg'] = mechanical_hadec(lat,lon,mid,wcs['ra_hours'],wcs['dec_deg'],pressure,temp)
            report['fit'] = fit(samples,lat)
            report['status'] = 'complete'
        except Exception as exc:
            report.update(status='failed',error=f'{type(exc).__name__}: {exc}')
        save()
    return json.dumps(report,allow_nan=False)
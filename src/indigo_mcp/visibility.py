"""Geometric sky visibility at the site configured on the selected mount."""

import json
import math
from datetime import datetime, timezone

import ephem


def number(value: object, label: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise ValueError(f'{label} must be a finite number in [{low}, {high}]')
    return value


async def sky_visibility(client, args):
    agent = args.get('agent_device', 'Mount Agent')
    if ('ra_hours' in args) != ('dec_deg' in args):
        raise ValueError('Provide both ra_hours and dec_deg, or neither')
    target = None
    if 'ra_hours' in args:
        ra = number(args['ra_hours'], 'ra_hours', 0, 24)
        if ra == 24:
            raise ValueError('ra_hours must be less than 24')
        dec = number(args['dec_deg'], 'dec_deg', -90, 90)
        target = ra, dec

    when = None
    if 'at' in args:
        when = datetime.fromisoformat(args['at'].replace('Z', '+00:00'))
        if when.tzinfo is None:
            raise ValueError('at requires an explicit UTC offset')
        when = when.astimezone(timezone.utc)

    async def read(device, name):
        props = await client.request_and_collect(device=device, prop_name=name, collect_timeout=1.5)
        if not props or props[-1].state.value != 'Ok':
            raise RuntimeError(f'{device}.{name}: missing or not Ok')
        return {i.name: i.value for i in props[-1].items}

    selection = await read(agent, 'FILTER_MOUNT_LIST')
    mounts = [name for name, on in selection.items() if name != 'NONE' and on is True]
    if len(mounts) != 1 or selection.get('NONE') is not False:
        raise RuntimeError('No unique mount selected')
    mount = mounts[0]
    connection = await read(mount, 'CONNECTION')
    if connection.get('CONNECTED') is not True or connection.get('DISCONNECTED') is not False:
        raise RuntimeError(f'{mount} is not connected')
    site = await read(mount, 'GEOGRAPHIC_COORDINATES')
    lat = number(site.get('LATITUDE'), 'latitude', -90, 90)
    lon = (number(site.get('LONGITUDE'), 'longitude', -180, 360) + 180) % 360 - 180
    when = when or datetime.now(timezone.utc)
    obs = ephem.Observer()
    obs.lat, obs.lon = math.radians(lat), math.radians(lon)
    obs.date, obs.epoch, obs.pressure = when, ephem.J2000, 0

    def equatorial(az, alt):
        r, d = obs.radec_of(math.radians(az), math.radians(alt))
        return {'ra_hours': math.degrees(r) / 15, 'dec_deg': math.degrees(d)}

    result = {'mount': mount, 'utc': when.isoformat(), 'latitude_deg': lat,
              'longitude_east_deg': lon, 'zenith_j2000': equatorial(0, 90),
              'horizon_j2000': [dict(azimuth_deg=a, **equatorial(a, 0)) for a in range(0, 360, 15)],
              'criterion': 'Geometric altitude > 0 degrees; excludes refraction, terrain and mount limits.'}
    if target is not None:
        ra, dec = target
        star = ephem.FixedBody()
        star._ra, star._dec, star._epoch = math.radians(ra * 15), math.radians(dec), ephem.J2000
        star.compute(obs)
        alt = math.degrees(star.alt)
        result['target'] = {'ra_hours': ra, 'dec_deg': dec, 'altitude_deg': alt,
                            'azimuth_deg': math.degrees(star.az), 'above_horizon': alt > 0}
    return json.dumps(result, allow_nan=False)
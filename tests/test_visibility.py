import json
from types import SimpleNamespace

import pytest

from indigo_mcp.tools import handle_tool


class Mount:
    def __init__(self, latitude=0, longitude=0):
        self.props = {
            ('Mount Agent', 'FILTER_MOUNT_LIST'): {'NONE': False, 'LX': True},
            ('LX', 'CONNECTION'): {'CONNECTED': True, 'DISCONNECTED': False},
            ('LX', 'GEOGRAPHIC_COORDINATES'): {'LATITUDE': latitude, 'LONGITUDE': longitude},
        }

    async def request_and_collect(self, device, prop_name, collect_timeout):
        return [SimpleNamespace(state=SimpleNamespace(value='Ok'), items=[
            SimpleNamespace(name=k, value=v) for k, v in self.props[(device, prop_name)].items()])]


async def call(mount, **args):
    return (await handle_tool(mount, 'indigo_sky_visibility', args))[0].text


@pytest.mark.asyncio
async def test_greenwich_j2000_meridian_and_opposite():
    # Greenwich sidereal time at J2000 noon is about 18h42m.
    for ra, sign in [(18.697, 1), (6.697, -1)]:
        r = json.loads(await call(Mount(), ra_hours=ra, dec_deg=0, at='2000-01-01T12:00:00Z'))
        assert r['target']['altitude_deg'] * sign > 89
        assert r['target']['above_horizon'] is (sign == 1)
        assert len(r['horizon_j2000']) == 24


@pytest.mark.asyncio
async def test_site_and_range_only():
    r = json.loads(await call(Mount(-32, 290), at='2026-12-08T19:00:00-03:00'))
    assert r['longitude_east_deg'] == -70 and r['latitude_deg'] == -32
    assert r['zenith_j2000']['dec_deg'] == pytest.approx(-32, abs=0.2)
    assert 'target' not in r
    p = r['horizon_j2000'][6]
    t = json.loads(await call(Mount(-32,-70), ra_hours=p['ra_hours'], dec_deg=p['dec_deg'], at=r['utc']))
    assert abs(t['target']['altitude_deg']) < 0.001
    assert t['target']['azimuth_deg'] == pytest.approx(90, abs=0.001)


@pytest.mark.asyncio
@pytest.mark.parametrize('args', [{'ra_hours': 1}, {'dec_deg': 0}, {'at':'2026-12-08T12:00:00'},
                                   {'ra_hours':24,'dec_deg':0}, {'ra_hours':0,'dec_deg':91}])
async def test_invalid_inputs(args):
    assert (await call(Mount(), **args)).startswith('Error:')


@pytest.mark.asyncio
async def test_no_configured_site():
    assert (await call(Mount(None, 0))).startswith('Error:')
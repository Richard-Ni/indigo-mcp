import pytest

from .test_polar_capture import AGENT, MOUNT, rig, prop
from indigo_mcp.polar_capture import preflight


@pytest.mark.parametrize('mode,error', [('partial', None), ('absent', 'no response'),
                                        ('alert', 'state=Alert'), ('offline', 'not connected')])
async def test_mount_lookup(mode, error):
    d = rig()
    key = AGENT, 'FILTER_MOUNT_LIST'
    if mode == 'alert':
        prop(d, *key, {'NONE': False, MOUNT: True}, 'Alert')
    if mode == 'offline':
        prop(d, MOUNT, 'CONNECTION', {'CONNECTED': False, 'DISCONNECTED': True})
    queries = []
    collect = d.request_and_collect

    async def partial(device='', prop_name='', collect_timeout=3):
        rows = await collect(device, prop_name, collect_timeout)
        if device:
            queries.append((device, prop_name))
        if mode == 'absent' or (mode == 'partial' and not device):
            return [p for p in rows if (p.device, p.name) != key]
        return rows

    d.request_and_collect = partial
    if error:
        with pytest.raises(RuntimeError, match=error):
            await preflight(d)
    else:
        assert (await preflight(d))['mount'] == MOUNT
    assert queries.count(key) == int(mode in ('partial', 'absent'))
    assert not d.writes
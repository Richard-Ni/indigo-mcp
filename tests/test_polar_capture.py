from datetime import datetime, timedelta, timezone

import pytest

from .test_plate_solve import CAMERA, IMAGER, SOLVER, START, Driver, run_events, vector

MOUNT = 'Test Mount'
AGENT = 'Mount Agent'
MODE = 'MOUNT_ON_COORDINATES_SET'
EQ = 'MOUNT_EQUATORIAL_COORDINATES'
EXPOSURE = 'AGENT_PLATESOLVER_EXPOSURE'


def prop(d, dev, name, items, state='Ok'):
    d.props[dev, name] = vector(dev, name, state, items, definition=True)


def rig(*runs):
    d = Driver(*runs)
    prop(d, AGENT, 'FILTER_MOUNT_LIST', {'NONE': False, MOUNT: True})
    prop(d, MOUNT, 'CONNECTION', {'CONNECTED': True, 'DISCONNECTED': False})
    prop(d, MOUNT, 'MOUNT_EPOCH', {'EPOCH': 0})
    prop(d, MOUNT, 'GEOGRAPHIC_COORDINATES', {'LATITUDE': 31, 'LONGITUDE': 270})
    for dev in (AGENT, MOUNT):
        prop(d, dev, 'MOUNT_PARK', {'PARKED': False, 'UNPARKED': True})
        prop(d, dev, MODE, {'TRACK': True, 'SYNC': False, 'SLEW': False})
        prop(d, dev, EQ, {'RA': 1, 'DEC': 33})
    prop(d, MOUNT, 'MOUNT_TRACKING', {'ON': True, 'OFF': False})
    prop(d, 'Guider Agent', START, {'GUIDING': False})
    prop(d, AGENT, START, {'SLEW': False})
    prop(d, 'Scripting Agent', 'SEQUENCE_STATE', {'STEP': -1})
    prop(d, SOLVER, EXPOSURE, {'EXPOSURE': 1})
    return d


async def test_readonly_preflight():
    from indigo_mcp.polar_capture import preflight
    d = rig()
    assert await preflight(d) == dict(mount=MOUNT, camera=CAMERA, latitude_deg=31, longitude_deg=-90)
    assert not d.writes


async def test_preflight_tolerates_alert_left_by_failed_solve():
    from indigo_mcp.polar_capture import preflight
    d = rig()
    prop(d, SOLVER, 'AGENT_START_PROCESS', {'SOLVE': False, 'SYNC': False}, 'Alert')
    prop(d, SOLVER, 'AGENT_PLATESOLVER_WCS', {'RA': 0, 'DEC': 0}, 'Alert')
    assert await preflight(d) == dict(mount=MOUNT, camera=CAMERA, latitude_deg=31, longitude_deg=-90)
    assert not d.writes
    prop(d, SOLVER, 'AGENT_START_PROCESS', {'SOLVE': True, 'SYNC': False}, 'Alert')
    with pytest.raises(RuntimeError):
        await preflight(d)


@pytest.mark.parametrize('dev,name,items,state', [
    ('Scripting Agent', 'SEQUENCE_STATE', {'STEP': 2}, 'Busy'),
    (MOUNT, 'MOUNT_PARK', {'PARKED': True, 'UNPARKED': False}, 'Ok'),
    (AGENT, MODE, {'SYNC': True, 'TRACK': False}, 'Ok'),
    (MOUNT, 'MOUNT_EPOCH', {'EPOCH': 2000}, 'Ok'),
    ('Guider Agent', START, {'GUIDING': True}, 'Ok'),
    (CAMERA, 'CCD_STREAMING', {'COUNT': -1}, 'Busy'),
    (IMAGER, 'FILTER_CCD_LIST', {CAMERA: True, 'other': True, 'NONE': False}, 'Ok'),
])
async def test_preflight_interlocks(dev, name, items, state):
    from indigo_mcp.polar_capture import preflight
    d = rig()
    prop(d, dev, name, items, state)
    with pytest.raises(RuntimeError):
        await preflight(d)
    assert not d.writes


@pytest.mark.parametrize('states,final_ra,success', [(['Busy', 'Ok'], 2, True),
    (['Ok'], 2, False), (['Busy', 'Ok'], 1, False), (['Busy', 'Alert'], 2, False)])
async def test_move_requires_physical_completion(states, final_ra, success):
    from indigo_mcp.polar_capture import preflight, slew_settle
    d = rig()
    site = await preflight(d)
    for state in states:
        for dev in (AGENT, MOUNT):
            d.pending.append(vector(dev, EQ, state, {'RA': final_ra, 'DEC': 44}))
    if success:
        assert (await slew_settle(d, site, 2, 44)).utcoffset() == timedelta(0)
    else:
        with pytest.raises(RuntimeError):
            await slew_settle(d, site, 2, 44)
    assert d.writes == [('newNumberVector', AGENT, EQ, {'RA': 2, 'DEC': 44})]


def timed_run(pairs, camera=CAMERA):
    events = run_events()
    events[1:1] = [vector(camera, 'CCD_EXPOSURE', s, {'EXPOSURE': v}) for s, v in pairs]
    return events


async def test_slew_enables_sidereal_tracking():
    from indigo_mcp.polar_capture import preflight, slew_settle
    d = rig()
    prop(d, MOUNT, 'MOUNT_TRACKING', {'ON': False, 'OFF': True})
    original_send = d.send_raw

    async def send_raw(data):
        await original_send(data)
        text = data.decode() if isinstance(data, bytes) else data
        if 'MOUNT_TRACKING' in text:
            prop(d, MOUNT, 'MOUNT_TRACKING', {'ON': True, 'OFF': False})

    d.send_raw = send_raw
    site = await preflight(d)
    for state in ('Busy', 'Ok'):
        for dev in (AGENT, MOUNT):
            d.pending.append(vector(dev, EQ, state, {'RA': 2, 'DEC': 44}))
    await slew_settle(d, site, 2, 44)
    assert ('newSwitchVector', MOUNT, 'MOUNT_TRACKING', {'ON': True}) in d.writes


async def test_one_timed_solve():
    from indigo_mcp.polar_capture import preflight, solve_one
    d = rig(timed_run([('Busy', 1), ('Busy', 0.25), ('Ok', 0)]))
    before = datetime.now(timezone.utc)
    result = await solve_one(d, await preflight(d))
    after = datetime.now(timezone.utc)
    start = datetime.fromisoformat(result['exposure_mid_utc']) - timedelta(seconds=.5)
    assert before <= start <= after and 'estimate' in result['timing_source']
    assert (result['ra_hours'], result['dec_deg'], result['epoch']) == (12.375, -33.125, 'J2000')
    assert d.writes == [('newSwitchVector', SOLVER, START, {'SOLVE': True})]


@pytest.mark.parametrize('pairs,camera', [([], CAMERA), ([('Busy', .5), ('Ok', 0)], CAMERA),
    ([('Busy', 1)], CAMERA), ([('Busy', 1), ('Ok', 0)] * 2, CAMERA),
    ([('Busy', 1), ('Ok', 0)], 'Other CCD'), ([('Busy', 1), ('Alert', 0)], CAMERA),
    ([('Busy', 1), ('Busy', .3), ('Busy', 1), ('Ok', 0)], CAMERA)])
async def test_ambiguous_exposure_not_reported(pairs, camera):
    from indigo_mcp.polar_capture import preflight, solve_one
    d = rig(timed_run(pairs, camera))
    with pytest.raises(RuntimeError):
        await solve_one(d, await preflight(d))
    assert len(d.writes) == 1


async def test_wrong_duration_or_changed_camera_no_write():
    from indigo_mcp.polar_capture import preflight, solve_one
    for key, values in [((SOLVER, EXPOSURE), {'EXPOSURE': 2}),
                        ((IMAGER, 'FILTER_CCD_LIST'), {'Other': True, 'NONE': False})]:
        d = rig()
        site = await preflight(d)
        prop(d, *key, values)
        with pytest.raises(RuntimeError):
            await solve_one(d, site)
        assert not d.writes


@pytest.mark.parametrize('case', ['after_wcs', 'wrong_target'])
async def test_frame_must_match_solution(case):
    from indigo_mcp.polar_capture import preflight, solve_one
    run = timed_run([('Busy', 1), ('Ok', 0)])
    if case == 'after_wcs':
        run = [run[0], *run[3:5], *run[1:3], run[-1]]
    else:
        run[1].items[0].target = 2
    d = rig(run)
    with pytest.raises(RuntimeError):
        await solve_one(d, await preflight(d))
    assert len(d.writes) == 1
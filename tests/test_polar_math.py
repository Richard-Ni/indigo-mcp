import math
from datetime import datetime, timezone

import numpy as np
import pytest


def test_plan_midpoints_of_visible_arcs():
    from indigo_mcp.polar_math import plan

    rows = plan(40)
    assert len(rows) == 24
    lat = math.radians(40)
    for ring in (0, 30, 60):
        dec = math.radians(ring)
        a, b = math.sin(lat)*math.sin(dec), math.cos(lat)*math.cos(dec)
        limit = math.acos((0.5-a)/b)
        group = [row for row in rows if row['ring_dec_deg'] == ring]
        assert len(group) == 8
        for i, row in enumerate(group):
            h = limit * ((i+0.5)/4-1)
            assert row['ha_hours'] == pytest.approx(math.degrees(h)/15)
            assert row['altitude_deg'] == pytest.approx(math.degrees(math.asin(a+b*math.cos(h))))
            assert row['altitude_deg'] > 30


def test_full_circle_and_impossible_plans():
    from indigo_mcp.polar_math import _ring, plan

    assert [p['ha_hours'] for p in _ring(90, 60)] == pytest.approx(np.arange(-10.5, 12, 3))
    for latitude in (-40, 0, 60, 90):
        with pytest.raises(ValueError, match='visible'):
            plan(latitude)


def test_target_is_mount_mean_of_date():
    import ephem
    from indigo_mcp.polar_math import target_j2000

    when = datetime(2050, 3, 15, tzinfo=timezone.utc)
    from indigo_mcp.polar_math import plan
    for row in plan(26.7):
        ra, dec = target_j2000(26.7, 100, when, row['ha_hours'], row['ring_dec_deg'])
        pos = ephem.Equatorial(math.radians(15*ra), math.radians(dec), epoch=ephem.J2000)
        of_date = ephem.Equatorial(pos, epoch=ephem.Date(when))
        assert math.degrees(of_date.dec) == pytest.approx(row['ring_dec_deg'], abs=0.00002)


def test_refraction_shifts_toward_zenith():
    from indigo_mcp.polar_math import mechanical_hadec, target_j2000

    site = (40, -110, datetime(2035, 8, 2, tzinfo=timezone.utc))
    target = target_j2000(*site, 0, -25)
    vacuum_h, vacuum_dec = mechanical_hadec(*site, *target, 0, 10)
    h, cold = mechanical_hadec(*site, *target, 1013, -5)
    _, warm = mechanical_hadec(*site, *target, 1013, 25)
    assert h == pytest.approx(vacuum_h, abs=0.0002)
    assert vacuum_dec + 0.02 < warm < cold < vacuum_dec + 0.06


def test_naive_times_rejected():
    from indigo_mcp.polar_math import target_j2000, mechanical_hadec

    args = (30, 30, datetime(2025, 1, 1), 0, 0)
    for function, extra in [(target_j2000, ()), (mechanical_hadec, (900, 10))]:
        with pytest.raises(ValueError, match='aware'):
            function(*args, *extra)


def _tilted_ring(ring, tilt=3, span=55):
    # Rotate an ideal declination circle around +y, then +z by 45 degrees.
    t, d = np.radians([tilt, ring])
    rows = []
    for h in np.radians(np.linspace(-span, span, 8)):
        x, y, z = np.cos(d)*np.cos(h), np.cos(d)*np.sin(h), np.sin(d)
        x, z = x*np.cos(t) + z*np.sin(t), z*np.cos(t) - x*np.sin(t)
        rows.append(dict(ring_dec_deg=ring, ha_hours=((np.degrees(np.arctan2(y, x))+45)/15),
                         dec_deg=np.degrees(np.arcsin(z))))
    return rows


@pytest.mark.parametrize('lat,expected', [(35, (3, 87)), (-35, (-9, -87))])
def test_known_axis_from_partial_arcs(lat, expected):
    from indigo_mcp.polar_math import fit

    result = fit(sum((_tilted_ring(d) for d in (0, 30, 60)), []), lat)
    for axis in [result['mean_axis'], *result['rings']]:
        assert (axis['ha_hours'], axis['dec_deg']) == pytest.approx(expected)
        assert axis['angular_error_deg'] == pytest.approx(3)
    assert len(result['rings']) == 3


def test_fit_diagnostics():
    from indigo_mcp.polar_math import fit

    result = fit(_tilted_ring(0, tilt=2) + _tilted_ring(30, tilt=4, span=12), 35)
    broad, narrow = result['rings']
    assert broad['rms_residual_deg'] < 1e-10
    assert 1 <= broad['condition_number'] < narrow['condition_number']
    assert result['dispersion_deg'] == pytest.approx(1)
    assert result['mean_axis']['angular_error_deg'] == pytest.approx(3)
    noisy = _tilted_ring(0)
    noisy[3]['dec_deg'] += 0.1
    assert 0.005 < fit(noisy, 40)['rings'][0]['rms_residual_deg'] < 0.1


def test_exact_pole_ha_is_undefined():
    from indigo_mcp.polar_math import fit

    result = fit(_tilted_ring(30, tilt=0), -45)
    assert result['mean_axis']['ha_hours'] is None
    assert result['rings'][0]['ha_hours'] is None
    assert result['mean_axis']['angular_error_deg'] == pytest.approx(0)


@pytest.mark.parametrize('samples', [[], _tilted_ring(30)[:2], _tilted_ring(30)[:1] * 8])
def test_underconstrained_fit_rejected(samples):
    from indigo_mcp.polar_math import fit

    with pytest.raises(ValueError, match='samples'):
        fit(samples, 30)
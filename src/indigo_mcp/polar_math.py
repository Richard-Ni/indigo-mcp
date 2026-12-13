"""Offline geometry for polar alignment. Hour angle increases westward."""

import math
from datetime import timezone

import ephem
import numpy as np


def _ring(lat_deg, dec_deg):
    lat, dec = map(math.radians, (lat_deg, dec_deg))
    a = math.sin(lat) * math.sin(dec)
    b = math.cos(lat) * math.cos(dec)
    if a + b <= 0.5 + 1e-15:
        raise ValueError(f'No visible arc above 30 degrees on ring {dec_deg} at latitude {lat_deg}')
    limit = math.pi if a - b >= 0.5 else math.acos((0.5 - a) / b)
    for i in range(8):
        h = limit * ((i + 0.5) / 4 - 1)
        yield dict(ring_dec_deg=dec_deg, ha_hours=math.degrees(h) / 15,
                   altitude_deg=math.degrees(math.asin(a + b * math.cos(h))))


def plan(lat_deg):
    """Choose eight mid-bin hour angles per fixed declination, above 30 deg."""
    return [row for dec in (0, 30, 60) for row in _ring(lat_deg, dec)]


def _observer(lat_deg, lon_deg, when, pressure, temp):
    if when.utcoffset() is None:
        raise ValueError('when must be timezone-aware')
    obs = ephem.Observer()
    obs.lat, obs.lon = map(math.radians, (lat_deg, lon_deg))
    obs.date, obs.epoch = when.astimezone(timezone.utc), ephem.J2000
    obs.pressure, obs.temp = pressure, temp
    return obs


def _rotate(x, y, z, lat):
    # Self-inverse rotation: HA Cartesian -> north, east, up, and vice versa.
    s, c = math.sin(lat), math.cos(lat)
    return -s*x + c*z, -y, c*x + s*z


def target_j2000(lat_deg, lon_deg, when, ha_hours, ring_dec_deg):
    """Precess the mount's mean-of-date target to INDIGO J2000; no refraction."""
    obs = _observer(lat_deg, lon_deg, when, 0, 10)
    jd = ephem.julian_date(obs.date)
    days = jd - 2451545.0
    t = days / 36525.0
    gmst = 280.46061837 + 360.98564736629*days + 0.000387933*t*t - t**3/38710000
    ra = math.radians((gmst + lon_deg - 15*ha_hours) % 360)
    now = ephem.Equatorial(ra, math.radians(ring_dec_deg), epoch=obs.date)
    target = ephem.Equatorial(now, epoch=ephem.J2000)
    return (math.degrees(target.ra) / 15) % 24, math.degrees(target.dec)


def mechanical_hadec(lat_deg, lon_deg, when, ra_hours, dec_deg, pressure_hpa, temp_c):
    """Observed (refracted) local HA in [-12, 12) hours and declination."""
    obs = _observer(lat_deg, lon_deg, when, pressure_hpa, temp_c)
    star = ephem.FixedBody()
    star._ra, star._dec, star._epoch = math.radians(ra_hours*15), math.radians(dec_deg), ephem.J2000
    star.compute(obs)
    az, alt = star.az, star.alt
    x, y, z = _rotate(math.cos(alt)*math.cos(az), math.cos(alt)*math.sin(az), math.sin(alt), obs.lat)
    return (math.degrees(math.atan2(y, x))/15 + 12) % 24 - 12, math.degrees(math.atan2(z, math.hypot(x, y)))


def _axis(normal, sign):
    x, y, z = normal
    rho = math.hypot(x, y)
    return dict(ha_hours=None if rho < 1e-12 else (math.degrees(math.atan2(y, x))/15 + 12) % 24 - 12,
                dec_deg=math.degrees(math.atan2(z, rho)),
                angular_error_deg=math.degrees(math.atan2(rho, sign*z)))


def fit(samples, lat_deg):
    """Fit one small circle per ring; average the hemisphere-oriented unit normals."""
    groups = {}
    for row in samples:
        h, d = map(math.radians, (15*row['ha_hours'], row['dec_deg']))
        groups.setdefault(row['ring_dec_deg'], []).append(
            (math.cos(d)*math.cos(h), math.cos(d)*math.sin(h), math.sin(d)))
    if not groups:
        raise ValueError('no samples to fit')
    sign = -1 if lat_deg < 0 else 1
    rings, normals = [], []
    for ring, points in sorted(groups.items()):
        points = np.asarray(points)
        _, s, vt = np.linalg.svd(points - points.mean(axis=0), full_matrices=False)
        if len(points) < 3 or s[1] <= 1e-12 or s[1] - s[2] <= 1e-12:
            raise ValueError(f'underconstrained samples on ring {ring}')
        normal = vt[-1]
        if sign*normal[2] < 0:
            normal = -normal
        normals.append(normal)
        radii = np.arccos(np.clip(points @ normal, -1, 1))
        rms = math.degrees(np.sqrt(np.mean((radii - radii.mean())**2)))
        rings.append(dict(ring_dec_deg=ring, count=len(points), rms_residual_deg=rms,
                          condition_number=float(s[0]/s[1]), **_axis(normal, sign)))
    mean = np.mean(normals, axis=0)
    mean /= np.linalg.norm(mean)
    separations = [math.atan2(np.linalg.norm(np.cross(n, mean)), n @ mean) for n in normals]
    dispersion = math.degrees(np.sqrt(np.mean(np.square(separations))))
    return dict(rings=rings, mean_axis=_axis(mean, sign), dispersion_deg=dispersion)
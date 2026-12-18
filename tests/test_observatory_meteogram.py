from datetime import datetime, timedelta, timezone

from scripts.observatory_meteogram import _beaufort, sun_altitude_deg

TZ8 = timezone(timedelta(hours=8))


def test_beaufort_scale_boundaries():
    assert _beaufort(0.0) == 0
    assert _beaufort(1.0) == 0      # 0.28 m/s
    assert _beaufort(5.0) == 1      # 1.39 m/s
    assert _beaufort(12.0) == 2     # 3.33 m/s
    assert _beaufort(20.0) == 4     # 5.56 m/s
    assert _beaufort(40.0) == 6     # 11.1 m/s
    assert _beaufort(70.0) == 8     # 19.4 m/s
    assert _beaufort(120.0) == 12   # 33.3 m/s


def test_sun_altitude_noon_versus_midnight():
    lat, lon = 37.74083333, 107.0794444  # 哈巴湖
    noon = datetime(2026, 12, 18, 12, 52, tzinfo=TZ8)
    midnight = datetime(2026, 12, 19, 0, 30, tzinfo=TZ8)
    noon_alt = sun_altitude_deg(noon, lat, lon)
    night_alt = sun_altitude_deg(midnight, lat, lon)
    # 冬至前后正午太阳高度约 29°（90 - 37.7 - 23.3），午夜低于 -60°
    assert 25.0 < noon_alt < 33.0
    assert night_alt < -50.0


def test_sun_altitude_peaks_near_local_noon():
    lat, lon = 43.47108, 87.1778  # 星明·南山，当地正午约 14:13 北京时间
    before = sun_altitude_deg(datetime(2026, 6, 21, 13, 0, tzinfo=TZ8), lat, lon)
    peak = sun_altitude_deg(datetime(2026, 6, 21, 14, 13, tzinfo=TZ8), lat, lon)
    after = sun_altitude_deg(datetime(2026, 6, 21, 15, 20, tzinfo=TZ8), lat, lon)
    assert peak > before and peak > after
    assert abs(before - after) < 1.0
    assert 65.0 < peak < 75.0  # 夏至正午高度约 90 - 43.47 + 23.44

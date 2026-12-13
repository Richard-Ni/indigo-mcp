from datetime import datetime, timezone

from scripts.observatory_status import assess, wind_ms


def test_assess_rejects_stale_closed_roof():
    data = {
        "AgeSeconds": 120,
        "RoofState": "closed",
        "RoofObservedAt": "2026-12-10T00:00:00Z",
    }
    result = assess(data, datetime(2026, 12, 10, 3, 0, tzinfo=timezone.utc))
    assert result["weather_fresh"]
    assert not result["roof_fresh"]
    assert not result["ready_for_observation"]


def test_assess_accepts_fresh_open_roof():
    data = {
        "AgeSeconds": 120,
        "RoofState": "open",
        "RoofObservedAt": "2026-12-10T02:00:00Z",
    }
    result = assess(data, datetime(2026, 12, 10, 2, 30, tzinfo=timezone.utc))
    assert result["ready_for_observation"]


def test_wind_conversion():
    assert wind_ms("5") == "1.4 m/s"

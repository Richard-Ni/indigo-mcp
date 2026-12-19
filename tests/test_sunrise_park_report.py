from datetime import datetime, timedelta, timezone

from scripts.sunrise_park_report import evaluate, render, sunrise_window

TZ8 = timezone(timedelta(hours=8))


def test_sunrise_window_matches_gemini_site():
    now = datetime(2026, 12, 19, 8, 0, 21, tzinfo=TZ8)
    sunrise = sunrise_window(now, 26.71666667, 100.0333333)
    expected = datetime(2026, 12, 19, 8, 2, 53, tzinfo=TZ8)
    assert abs((sunrise - expected).total_seconds()) < 120


def test_render_all_parked_has_table_without_alert():
    now = datetime(2026, 12, 19, 8, 0, tzinfo=TZ8)
    entries = [{"name": "a", "status": "parked", "parked": True, "detail": "赤道仪 Mount LX200 已连接"}]
    text = render(now, now, entries)
    assert not text.startswith("@所有人")
    assert "| a | ✅ 已 Park | 赤道仪 Mount LX200 已连接 |" in text
    assert "全部确认已 Park" in text


def test_render_unconfirmed_adds_alert_and_summary():
    now = datetime(2026, 12, 19, 8, 0, tzinfo=TZ8)
    entries = [
        {"name": "a", "status": "parked", "parked": True, "detail": "赤道仪 Mount LX200 已连接"},
        {"name": "b", "status": "offline", "parked": False, "detail": "取不到 INDIGO 端口（HTTP 404）"},
    ]
    text = render(now, now, entries)
    assert text.startswith("@所有人")
    assert "需人工确认" in text
    assert "| b | ❌ 离线 |" in text


def test_evaluate_states():
    offline = evaluate("x", None, "HTTP 404", {})
    assert offline["status"] == "offline" and offline["parked"] is False
    unparked = evaluate("y", 7624, None, {
        "driver": "Mount LX200", "connected": True,
        "park": {"PARKED": False, "UNPARKED": True},
    })
    assert unparked["status"] == "unparked"
    unknown = evaluate("z", 7624, None, {"connected": None, "mounted_steps": [], "mount_error": "boom"})
    assert unknown["status"] == "unknown" and "boom" in unknown["detail"]
    parked = evaluate("w", 7624, None, {
        "driver": "Mount SynScan", "connected": True, "mounted_steps": ["select ..."],
        "park": {"PARKED": True, "UNPARKED": False},
    })
    assert parked["status"] == "parked" and "本次已按配置表挂载驱动" in parked["detail"]

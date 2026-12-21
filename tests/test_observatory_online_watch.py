from datetime import datetime, timedelta, timezone

from scripts.observatory_online_watch import diff_states, render

TZ8 = timezone(timedelta(hours=8))


def test_diff_states_baseline_no_notification():
    cur = {"a": {"online": False, "detail": "HTTP 409"}}
    assert diff_states({}, cur) == []


def test_diff_states_detects_down_and_up():
    prev = {
        "a": {"online": True, "detail": "INDIGO 可连接"},
        "b": {"online": False, "detail": "HTTP 409"},
        "c": {"online": True, "detail": "INDIGO 可连接"},
    }
    cur = {
        "a": {"online": False, "detail": "HTTP 409"},
        "b": {"online": True, "detail": "INDIGO 可连接"},
        "c": {"online": True, "detail": "INDIGO 可连接"},
    }
    changes = diff_states(prev, cur)
    assert [(c["name"], c["online"]) for c in changes] == [("a", False), ("b", True)]


def test_diff_states_new_device_skipped():
    prev = {"a": {"online": True}}
    cur = {
        "a": {"online": True, "detail": ""},
        "d": {"online": False, "detail": "HTTP 404"},
    }
    assert diff_states(prev, cur) == []


def test_render_lists_changes_without_ports():
    now = datetime(2026, 12, 21, 16, 5, tzinfo=TZ8)
    text = render(now, [
        {"name": "gemini-svbony", "online": False, "detail": "indigo-port 返回 HTTP 409"},
        {"name": "gemini-zwx", "online": True, "detail": "INDIGO 可连接"},
    ])
    assert text == (
        "gemini-svbony 下线（北京时间 2026-12-21 16:05，UTC 2026-12-21 08:05）\n"
        "gemini-zwx 上线（北京时间 2026-12-21 16:05，UTC 2026-12-21 08:05）"
    )
    assert "127.0.0.1" not in text and "19002" not in text and "HTTP" not in text

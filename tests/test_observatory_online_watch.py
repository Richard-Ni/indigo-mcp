from datetime import datetime, timedelta, timezone

from scripts.observatory_online_watch import decide, diff_states, render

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

def _res(**kw):
    """kw: name=("online"|"down"|"unknown", detail, kind)"""
    table = {"online": (True, "INDIGO 可连接", "ok"),
             "down": (False, "INDIGO 端口无响应", "indigo_down"),
             "nova_down": (False, "indigo-port 返回 HTTP 409", "nova_offline"),
             "unknown": (None, "查询 indigo-port 失败：URLError", "nova_unreachable")}
    return {k: table[v] for k, v in kw.items()}


def _state(devices, ip="1.1.1.1", changed_at=None, pending=None):
    return {"devices": {k: {"online": v, "detail": ""} for k, v in devices.items()},
            "egress_ip": ip, "egress_changed_at": changed_at, "pending_offline": pending or {}}


NOW = datetime(2026, 12, 24, 3, 2, tzinfo=TZ8)


def test_nova_unreachable_keeps_previous_state():
    prev = _state({"a": True, "b": True})
    out = decide(prev, _res(a="unknown", b="unknown"), NOW, "1.1.1.1")
    assert out["changes"] == []
    assert out["decision"] == "held"
    assert all(v["online"] is True for v in out["devices"].values())


def test_egress_ip_change_suppresses_offline():
    prev = _state({"a": True, "b": True, "c": True}, ip="1.1.1.1")
    out = decide(prev, _res(a="nova_down", b="nova_down", c="nova_down"), NOW, "2.2.2.2")
    assert out["changes"] == []
    assert out["egress_changed_at"] == NOW.isoformat(timespec="seconds")
    assert all(v["online"] is True for v in out["devices"].values())


def test_egress_cooldown_blocks_notification_until_window_passes():
    changed = NOW.isoformat(timespec="seconds")
    prev = _state({"a": True, "b": True}, ip="2.2.2.2", changed_at=changed)
    # 6 分钟后仍在冷却窗口
    out = decide(prev, _res(a="nova_down", b="nova_down"), NOW + timedelta(minutes=6), "2.2.2.2")
    assert out["changes"] == []
    # 16 分钟后允许判定（此时走批量确认，先挂起）
    later = NOW + timedelta(minutes=16)
    out2 = decide(out, _res(a="nova_down", b="nova_down"), later, "2.2.2.2")
    assert out2["changes"] == []
    assert set(out2["pending_offline"]) == {"a", "b"}
    out3 = decide(out2, _res(a="nova_down", b="nova_down"), later + timedelta(minutes=6), "2.2.2.2")
    assert [(c["name"], c["online"]) for c in out3["changes"]] == [("a", False), ("b", False)]


def test_single_device_offline_notifies_immediately():
    prev = _state({"a": True, "b": True})
    out = decide(prev, _res(a="down", b="online"), NOW, "1.1.1.1")
    assert [(c["name"], c["online"]) for c in out["changes"]] == [("a", False)]
    assert out["decision"] == "notify"


def test_batch_offline_requires_confirmation():
    prev = _state({"a": True, "b": True, "c": True})
    out = decide(prev, _res(a="nova_down", b="nova_down", c="nova_down"), NOW, "1.1.1.1")
    assert out["changes"] == []
    assert set(out["pending_offline"]) == {"a", "b", "c"}
    out2 = decide(out, _res(a="nova_down", b="nova_down", c="online"), NOW + timedelta(minutes=6), "1.1.1.1")
    assert sorted(c["name"] for c in out2["changes"]) == ["a", "b"]
    assert out2["pending_offline"] == {}


def test_recovery_clears_pending_and_notifies():
    prev = _state({"a": True, "b": True}, pending={"a": {"since": "x"}})
    prev["devices"]["a"]["online"] = True
    out = decide(prev, _res(a="online", b="online"), NOW, "1.1.1.1")
    assert out["changes"] == []
    assert out["pending_offline"] == {}
    assert out["decision"] == "silent"

def test_unknown_egress_ip_suppresses_offline():
    prev = _state({"a": True}, ip="1.1.1.1")
    out = decide(prev, _res(a="down"), NOW, None)
    assert out["changes"] == []
    assert out["devices"]["a"]["online"] is True

import json

from scripts import egress_ip_watch as w


def test_baseline_run_is_silent(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(w, "fetch_ip", lambda *a, **k: "1.1.1.1")
    st, hi = tmp_path / "s.json", tmp_path / "h.jsonl"
    w.main(["--state", str(st), "--history", str(hi)])
    assert capsys.readouterr().out == ""
    assert json.loads(st.read_text())["ip"] == "1.1.1.1"


def test_unchanged_ip_is_silent(tmp_path, monkeypatch, capsys):
    st, hi = tmp_path / "s.json", tmp_path / "h.jsonl"
    st.write_text(json.dumps({"ip": "1.1.1.1"}))
    monkeypatch.setattr(w, "fetch_ip", lambda *a, **k: "1.1.1.1")
    w.main(["--state", str(st), "--history", str(hi)])
    assert capsys.readouterr().out == ""


def test_changed_ip_notifies_with_both_timezones(tmp_path, monkeypatch, capsys):
    st, hi = tmp_path / "s.json", tmp_path / "h.jsonl"
    st.write_text(json.dumps({"ip": "1.1.1.1"}))
    monkeypatch.setattr(w, "fetch_ip", lambda *a, **k: "2.2.2.2")
    w.main(["--state", str(st), "--history", str(hi)])
    out = capsys.readouterr().out
    assert "1.1.1.1 → 2.2.2.2" in out
    assert "北京时间" in out and "UTC" in out
    assert json.loads(st.read_text())["ip"] == "2.2.2.2"


def test_fetch_failure_is_silent_and_keeps_state(tmp_path, monkeypatch, capsys):
    st, hi = tmp_path / "s.json", tmp_path / "h.jsonl"
    st.write_text(json.dumps({"ip": "1.1.1.1"}))
    monkeypatch.setattr(w, "fetch_ip", lambda *a, **k: None)
    w.main(["--state", str(st), "--history", str(hi)])
    assert capsys.readouterr().out == ""
    assert json.loads(st.read_text())["ip"] == "1.1.1.1"

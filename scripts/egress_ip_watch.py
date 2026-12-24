#!/usr/bin/env python3
"""本机出口公网 IP 变更监听：IP 变化时输出一行通知文本，无变化时静默（cron 静默）。

背景：办公网出口约每 3 天在凌晨 03:00–03:02 重拨换 IP；安全组白名单更新有延迟，
期间本机访问 nova.arcblue.net 的 INDIGO 端口会超时，远程台上下线巡检看起来像“设备批量下线”。
这个脚本只做一件事：IP 变了就喊一声，让群里知道是出口 IP 变更。

用法：
    python3 scripts/egress_ip_watch.py
    python3 scripts/egress_ip_watch.py --state /tmp/ip.json --history /tmp/ip.jsonl
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import urllib.request
from pathlib import Path

TZ = dt.timezone(dt.timedelta(hours=8))
DEFAULT_STATE = Path.home() / ".hermes" / "cache" / "egress-ip-watch.json"
DEFAULT_HISTORY = Path.home() / ".hermes" / "cache" / "egress-ip-watch-history.jsonl"
DEFAULT_URLS = ("https://api.ipify.org", "https://ifconfig.me/ip")


def fetch_ip(urls: tuple[str, ...] = DEFAULT_URLS, timeout: float = 8.0) -> str | None:
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "egress-ip-watch"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ip = resp.read(200).decode("utf-8", "replace").strip()
            if ip and len(ip) <= 64 and " " not in ip and "<" not in ip:
                return ip
        except Exception:  # noqa: BLE001
            continue
    return None


def render(now: dt.datetime, old: str, new: str) -> str:
    stamp = (f"北京时间 {now.astimezone(TZ):%Y-%m-%d %H:%M}，"
             f"UTC {now.astimezone(dt.timezone.utc):%Y-%m-%d %H:%M}")
    return (f"本机出口 IP 变更：{old} → {new}（{stamp}）\n"
            "出口 IP 变更后，云端安全组白名单需要刷新才放行新 IP，期间远程台设备可能探测不到（不是设备掉线）。")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=str(DEFAULT_STATE))
    parser.add_argument("--history", default=str(DEFAULT_HISTORY))
    args = parser.parse_args(argv)

    state_path = Path(args.state)
    history_path = Path(args.history)

    ip = fetch_ip()
    if not ip:
        return 0  # 查不到出口 IP（本机网络本身不通）时不判断、不通知

    now = dt.datetime.now(TZ)
    prev = {}
    if state_path.exists():
        try:
            prev = json.loads(state_path.read_text())
        except Exception:  # noqa: BLE001
            prev = {}

    old = prev.get("ip")
    changed = bool(old) and old != ip
    state = {"ip": ip, "checked_at": now.isoformat(timespec="seconds"),
             "since": now.isoformat(timespec="seconds") if (not old or changed) else prev.get("since")}

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    history_path.parent.mkdir(parents=True, exist_ok=True)
    with history_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": now.isoformat(timespec="seconds"), "ip": ip,
                             "previous_ip": old, "changed": changed}, ensure_ascii=False) + "\n")

    if changed:
        print(render(now, old, ip))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

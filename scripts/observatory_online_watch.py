#!/usr/bin/env python3
"""远程台设备上下线巡检：每台设备比对上次状态，只有状态变化才输出通知文本。

设备清单来自 scripts/observatory_devices.json（name / nova_id / mount_driver）。
在线判定：Nova indigo-port 可取得端口，且 TCP 连接上 INDIGO 后发送 getProperties 能收到响应。
状态保存在 --state 指定的 JSON 中；首次运行只建立基线，不输出。
有变化时输出若干行（每条一行 `- 🟢/🔴 设备名 已上线/已下线（…）`），无变化时无输出（cron 不发消息）。

用法：
    python3 scripts/observatory_online_watch.py                      # 状态文件默认 ~/.hermes/cache/observatory-online-watch.json
    python3 scripts/observatory_online_watch.py --state /tmp/x.json
    python3 scripts/observatory_online_watch.py --devices scripts/observatory_devices.json
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path

NOVA = "https://nova.arcblue.net/api/v1/admin"
HOST = "nova.arcblue.net"
TZ = dt.timezone(dt.timedelta(hours=8))
DEVICES_FILE = Path(__file__).resolve().parent / "observatory_devices.json"
DEFAULT_STATE = Path.home() / ".hermes" / "cache" / "observatory-online-watch.json"


def nova_token() -> str:
    token = os.environ.get("NOVA_PAT")
    if token:
        return token
    env = Path.home() / ".hermes" / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("NOVA_PAT="):
                return line.split("=", 1)[1].strip()
    raise RuntimeError("NOVA_PAT is not configured")


def nova_get(path: str) -> dict:
    req = urllib.request.Request(NOVA + path, headers={"Authorization": "Bearer " + nova_token()})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def indigo_responds(port: int, timeout: float = 8.0) -> bool:
    """TCP 连上 indigo 端口，发送 getProperties 并检查是否有任何响应字节。"""
    try:
        with socket.create_connection((HOST, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'{"getProperties":{"version":512}}\n')
            return len(sock.recv(1024)) > 0
    except Exception:  # noqa: BLE001
        return False


def probe_device(nova_id: str) -> tuple[bool, str]:
    """返回 (online, detail)。"""
    try:
        resp = nova_get(f"/devices/{nova_id}/indigo-port")
        port = resp.get("indigo_port")
    except urllib.error.HTTPError as exc:
        return False, f"indigo-port 返回 HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001
        return False, f"查询 indigo-port 失败：{type(exc).__name__}"
    if not port:
        return False, "响应里没有 indigo_port"
    if not indigo_responds(int(port)):
        return False, "INDIGO 端口无响应"
    return True, "INDIGO 可连接"


def load_devices(path: Path) -> list[dict]:
    data = json.loads(path.read_text())
    devices = data.get("devices", data) if isinstance(data, dict) else data
    result = []
    for dev in devices:
        if dev.get("name") and dev.get("nova_id"):
            result.append({"name": dev["name"], "nova_id": dev["nova_id"]})
    return result


def diff_states(prev: dict, cur: dict) -> list[dict]:
    """prev/cur: {name: {"online": bool, "detail": str}} → 状态变化的列表。

    未出现在 prev 里的设备（首次基线/新增设备）不算变化，不通知。
    """
    changes = []
    for name, now in cur.items():
        before = prev.get(name)
        if not before:
            continue
        if bool(before.get("online")) != bool(now["online"]):
            changes.append({"name": name, "online": bool(now["online"]), "detail": now.get("detail", "")})
    return changes


def render(now: dt.datetime, changes: list[dict]) -> str:
    stamp_cst = now.astimezone(TZ).strftime("%Y-%m-%d %H:%M")
    stamp_utc = now.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    stamp = f"北京时间 {stamp_cst}，UTC {stamp_utc}"
    lines = []
    for ch in changes:
        state = "上线" if ch["online"] else "下线"
        lines.append(f"{ch['name']} {state}（{stamp}）")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=str(DEFAULT_STATE))
    parser.add_argument("--devices", default=str(DEVICES_FILE))
    args = parser.parse_args(argv)

    state_path = Path(args.state)
    devices = load_devices(Path(args.devices))

    prev: dict = {}
    if state_path.exists():
        try:
            prev = json.loads(state_path.read_text()).get("devices", {})
        except Exception:  # noqa: BLE001
            prev = {}

    now = dt.datetime.now(TZ)
    cur = {}
    for dev in devices:
        online, detail = probe_device(dev["nova_id"])
        cur[dev["name"]] = {"online": online, "detail": detail}

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(
        {"updated_at": now.isoformat(timespec="seconds"),
         "devices": {k: {**v, "at": now.isoformat(timespec="seconds")} for k, v in cur.items()}},
        ensure_ascii=False, indent=2) + "\n")

    changes = diff_states(prev, cur)
    if changes:
        print(render(now, changes))
    return 0


if __name__ == "__main__":
    sys.exit(main())

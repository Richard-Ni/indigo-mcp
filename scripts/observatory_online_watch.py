#!/usr/bin/env python3
"""远程台设备上下线巡检：每台设备比对上次状态，只有状态变化才输出通知文本。

设备清单来自 scripts/observatory_devices.json（name / nova_id / mount_driver）。
在线判定：Nova indigo-port 可取得端口，且 TCP 连接上 INDIGO 后发送 getProperties 能收到响应。
状态保存在 --state 指定的 JSON 中；首次运行只建立基线，不输出。
有变化时输出若干行（每条一行 `- 🟢/🔴 设备名 已上线/已下线（…）`），无变化时无输出（cron 不发消息）。

防误报（本机出口网络问题不应播报成设备掉线）：
- 记录本机出口公网 IP；IP 变化后的冷却窗口内（默认 15 分钟）不把探测失败判为下线——
  出口 IP 变更后云端安全组/白名单需要时间跟上，期间访问被拒是我们自己这边的问题。
- 查询 Nova indigo-port 本身失败（网络错误/超时/5xx）只算“未知”，保持上一次状态，不翻转。
- 多台设备在同一轮同时转为失败时，要求下一轮仍然失败才通知（避免一次网络抖动播报成多地同时掉线）。
- 单台设备探测失败会重试一次再下结论。
- 每轮探测结果（含失败类别 kind）追加写入 history JSONL，方便事后回溯。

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
import time
import urllib.error
import urllib.request
from pathlib import Path

NOVA = "https://nova.arcblue.net/api/v1/admin"
HOST = "nova.arcblue.net"
TZ = dt.timezone(dt.timedelta(hours=8))
DEVICES_FILE = Path(__file__).resolve().parent / "observatory_devices.json"
DEFAULT_STATE = Path.home() / ".hermes" / "cache" / "observatory-online-watch.json"
DEFAULT_HISTORY = Path.home() / ".hermes" / "cache" / "observatory-online-watch-history.jsonl"
EGRESS_URLS = ("https://api.ipify.org", "https://ifconfig.me/ip")

# 探测结果类别
OK = "ok"                               # INDIGO 可连接
NOVA_OFFLINE = "nova_offline"           # Nova 明确回 404/409：设备代理不存在/设备离线
NOVA_UNREACHABLE = "nova_unreachable"   # 我们侧访问 Nova 失败（网络/超时/5xx）→ 无法判定
INDIGO_DOWN = "indigo_down"             # 端口拿到了但 INDIGO 不应答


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


def nova_get(path: str, base: str = NOVA, timeout: float = 15.0) -> dict:
    req = urllib.request.Request(base.rstrip("/") + path, headers={"Authorization": "Bearer " + nova_token()})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)


def indigo_responds(host: str, port: int, timeout: float = 8.0) -> bool:
    """TCP 连上 indigo 端口，发送 getProperties 并检查是否有任何响应字节。"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b'{"getProperties":{"version":512}}\n')
            return len(sock.recv(1024)) > 0
    except Exception:  # noqa: BLE001
        return False


def egress_ip(urls: tuple[str, ...] = EGRESS_URLS, timeout: float = 8.0) -> str | None:
    """查本机出口公网 IP；全部失败返回 None。"""
    for url in urls:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "observatory-online-watch"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                ip = resp.read(200).decode("utf-8", "replace").strip()
            if ip and len(ip) <= 64 and " " not in ip and "<" not in ip:
                return ip
        except Exception:  # noqa: BLE001
            continue
    return None


def probe_device(nova_id: str, base: str = NOVA, attempts: int = 2, retry_delay: float = 3.0,
                 sleep=time.sleep) -> tuple[bool | None, str, str]:
    """返回 (online, detail, kind)；online 为 None 表示这轮无法判定（我们侧访问 Nova 失败）。"""
    detail, kind = "未探测", NOVA_UNREACHABLE
    for i in range(max(1, attempts)):
        try:
            resp = nova_get(f"/devices/{nova_id}/indigo-port", base=base)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 409):
                return False, f"indigo-port 返回 HTTP {exc.code}", NOVA_OFFLINE
            detail, kind = f"indigo-port 返回 HTTP {exc.code}", NOVA_UNREACHABLE
        except Exception as exc:  # noqa: BLE001
            detail, kind = f"查询 indigo-port 失败：{type(exc).__name__}", NOVA_UNREACHABLE
        else:
            port = resp.get("indigo_port")
            host = resp.get("indigo_host") or HOST
            if not port:
                detail, kind = "响应里没有 indigo_port", NOVA_UNREACHABLE
            elif not indigo_responds(host, int(port)):
                detail, kind = "INDIGO 端口无响应", INDIGO_DOWN
            else:
                return True, "INDIGO 可连接", OK
        if i + 1 < max(1, attempts):
            sleep(retry_delay)
    if kind == NOVA_UNREACHABLE:
        return None, detail, kind
    return False, detail, kind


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
    online 为 None（本轮无法判定）的设备跳过。
    """
    changes = []
    for name, now in cur.items():
        before = prev.get(name)
        if not before:
            continue
        if now.get("online") is None:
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


def decide(prev_state: dict, results: dict, now: dt.datetime, ip: str | None,
           cooldown_minutes: float = 15.0, multi_threshold: int = 2,
           egress_checked: bool = True) -> dict:
    """根据上一状态与本轮探测结果决定新状态和要通知的变化（纯函数，便于测试）。

    prev_state: {"devices": {...}, "egress_ip": str|None, "egress_changed_at": iso|None,
                 "pending_offline": {name: {...}}}
    results: {name: (online, detail, kind)}
    ip: 本轮出口 IP，None 表示没查到

    返回 {"devices", "egress_ip", "egress_changed_at", "pending_offline",
          "changes", "decision", "reason"}
    """
    prev_devices: dict = prev_state.get("devices", {}) or {}
    prev_ip = prev_state.get("egress_ip")
    changed_at = prev_state.get("egress_changed_at")
    pending: dict = dict(prev_state.get("pending_offline") or {})

    if ip and prev_ip and ip != prev_ip:
        changed_at = now.isoformat(timespec="seconds")
    cooling = False
    if changed_at:
        try:
            cooling = (now - dt.datetime.fromisoformat(changed_at)) < dt.timedelta(minutes=cooldown_minutes)
        except Exception:  # noqa: BLE001
            cooling = False
    # 查不到出口 IP（本机出网本身有问题）时同样不把失败判成设备下线
    unverified_network = cooling or (egress_checked and not ip)

    cur_devices: dict = {}
    changes: list[dict] = []
    reasons: list[str] = []
    baseline = not prev_devices

    newly_down = [name for name, (online, _detail, _kind) in results.items()
                  if online is not None and online is False and bool(prev_devices.get(name, {}).get("online"))]
    batch = len(newly_down) >= multi_threshold

    for name, (online, detail, kind) in results.items():
        before = prev_devices.get(name)
        entry = {"online": online, "detail": detail, "kind": kind}
        if online is None:
            # 我们侧访问 Nova 失败：本轮无法判定，沿用上一状态
            if before is not None:
                cur_devices[name] = {"online": before.get("online"), "detail": detail, "kind": kind,
                                     "note": "本轮无法判定，沿用上一次状态"}
            else:
                cur_devices[name] = {"online": None, "detail": detail, "kind": kind}
            reasons.append(f"{name}: unverifiable ({detail})")
            continue
        if before is None:
            cur_devices[name] = entry
            continue
        was = bool(before.get("online"))
        if online:
            pending.pop(name, None)
            cur_devices[name] = entry
            if not was:
                changes.append({"name": name, "online": True, "detail": detail})
        elif not was:
            cur_devices[name] = entry
        elif unverified_network:
            cur_devices[name] = dict(before, kind=kind,
                                     note=f"本机出口不可确认（IP 变更冷却中或查不到出口 IP），忽略本轮失败（{detail}）")
            reasons.append(f"{name}: suppressed (egress unverified: cooling={cooling}, ip={ip}; {detail})")
        elif batch and name not in pending:
            pending[name] = {"since": now.isoformat(timespec="seconds"), "detail": detail, "kind": kind}
            cur_devices[name] = dict(before, kind=kind,
                                     note=f"疑似批量掉线，等待下一轮确认（{detail}）")
            reasons.append(f"{name}: held for confirmation ({detail})")
        else:
            pending.pop(name, None)
            cur_devices[name] = entry
            changes.append({"name": name, "online": False, "detail": detail})

    if baseline:
        decision = "baseline"
    elif changes:
        decision = "notify"
    elif reasons:
        decision = "held"
    else:
        decision = "silent"

    return {"devices": cur_devices, "egress_ip": ip or prev_ip, "egress_changed_at": changed_at,
            "pending_offline": pending, "changes": changes, "decision": decision,
            "reason": "; ".join(reasons)}


def append_history(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", default=str(DEFAULT_STATE))
    parser.add_argument("--history", default=str(DEFAULT_HISTORY))
    parser.add_argument("--devices", default=str(DEVICES_FILE))
    parser.add_argument("--nova-base", default=NOVA)
    parser.add_argument("--attempts", type=int, default=2)
    parser.add_argument("--retry-delay", type=float, default=3.0)
    parser.add_argument("--cooldown-minutes", type=float, default=15.0)
    parser.add_argument("--no-egress-check", action="store_true")
    args = parser.parse_args(argv)

    state_path = Path(args.state)
    devices = load_devices(Path(args.devices))

    prev_state: dict = {}
    if state_path.exists():
        try:
            prev_state = json.loads(state_path.read_text())
        except Exception:  # noqa: BLE001
            prev_state = {}

    now = dt.datetime.now(TZ)
    ip = None if args.no_egress_check else egress_ip()

    results = {}
    for dev in devices:
        results[dev["name"]] = probe_device(dev["nova_id"], base=args.nova_base,
                                            attempts=args.attempts, retry_delay=args.retry_delay)

    outcome = decide(prev_state, results, now, ip, cooldown_minutes=args.cooldown_minutes,
                     egress_checked=not args.no_egress_check)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({
        "updated_at": now.isoformat(timespec="seconds"),
        "egress_ip": outcome["egress_ip"],
        "egress_changed_at": outcome["egress_changed_at"],
        "devices": {k: {**v, "at": now.isoformat(timespec="seconds")} for k, v in outcome["devices"].items()},
        "pending_offline": outcome["pending_offline"],
    }, ensure_ascii=False, indent=2) + "\n")

    append_history(Path(args.history), {
        "at": now.isoformat(timespec="seconds"),
        "egress_ip": ip,
        "egress_changed_at": outcome["egress_changed_at"],
        "devices": {k: {"online": v[0], "detail": v[1], "kind": v[2]} for k, v in results.items()},
        "changes": outcome["changes"],
        "pending_offline": list(outcome["pending_offline"]),
        "decision": outcome["decision"],
        "reason": outcome["reason"],
    })

    if outcome["changes"]:
        print(render(now, outcome["changes"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

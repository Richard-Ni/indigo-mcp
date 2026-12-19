#!/usr/bin/env python3
"""远程台日出 Park 状态检查（人话 + Markdown 表格）。

设备配置表：scripts/observatory_devices.json（name / nova_id / mount_driver）。
每台设备：Nova indigo-port 判在线 → indigo-mcp IndigoClient 读 Mount Agent 状态 →
赤道仪驱动未连接时按表通过 Mount Agent 选中并连接（不会发送转向 / Park / 时间修改）→
读 Mount Agent.MOUNT_PARK。任一设备未确认已 Park 时首行 @所有人。

用法：
    python3 scripts/sunrise_park_report.py                 # 当日已报会静默退出
    python3 scripts/sunrise_park_report.py --state /tmp/state.json
    python3 scripts/sunrise_park_report.py --devices scripts/observatory_devices.json
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from indigo_mcp.client import IndigoClient  # noqa: E402
from indigo_mcp.mount_connect import ensure_mount_connected, read_mount_state  # noqa: E402

NOVA = "https://nova.arcblue.net/api/v1/admin"
DEVICES_FILE = Path(__file__).resolve().parent / "observatory_devices.json"
HOST = "nova.arcblue.net"
TZ = dt.timezone(dt.timedelta(hours=8))
STATE = Path.home() / ".hermes" / "cache" / "gemini-sunrise-park-report.json"
# Gemini 台址固定坐标（双子台当地日出按此计算）
DEFAULT_LAT = 26.71666667
DEFAULT_LON = 100.0333333

STATUS_LABEL = {
    "parked": "✅ 已 Park",
    "unparked": "⚠️ 未 Park",
    "unknown": "⚠️ 无法确认",
    "error": "⚠️ 检查失败",
    "offline": "❌ 离线",
}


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


def device_port(nova_id: str, attempts: int = 3, delay: float = 4.0) -> tuple[int | None, str | None]:
    """Return (port, error) — port None means the device proxy is absent (offline)."""
    last = None
    for i in range(attempts):
        try:
            port = nova_get(f"/devices/{nova_id}/indigo-port").get("indigo_port")
            if port:
                return int(port), None
            last = "响应里没有 indigo_port"
        except urllib.error.HTTPError as exc:
            last = f"HTTP {exc.code}"
        except Exception as exc:  # noqa: BLE001
            last = f"{type(exc).__name__}: {exc}"
        if i + 1 < attempts:
            time.sleep(delay)
    return None, last


def _julian_day(year: int, month: int, day: int) -> float:
    if month <= 2:
        year -= 1
        month += 12
    a = year // 100
    b = 2 - a + a // 4
    return math.floor(365.25 * (year + 4716)) + math.floor(30.6001 * (month + 1)) + day + b - 1524.5


def _jd_to_datetime(jd: float) -> dt.datetime:
    return dt.datetime.fromtimestamp((jd - 2440587.5) * 86400.0, dt.timezone.utc)


def _sunrise_utc(day: dt.date, latitude: float, longitude: float):
    """Sunrise for a calendar date at the site (NOAA algorithm, no ephem)."""
    radians = math.radians
    jd = _julian_day(day.year, day.month, day.day)
    n = math.ceil(jd - 2451545.0 + 0.0008)
    j_star = n - longitude / 360.0
    mean_anomaly = (357.5291 + 0.98560028 * j_star) % 360.0
    center = (
        1.9148 * math.sin(radians(mean_anomaly))
        + 0.0200 * math.sin(radians(2 * mean_anomaly))
        + 0.0003 * math.sin(radians(3 * mean_anomaly))
    )
    ecliptic_lon = (mean_anomaly + center + 180.0 + 102.9372) % 360.0
    transit = (
        2451545.0
        + j_star
        + 0.0053 * math.sin(radians(mean_anomaly))
        - 0.0069 * math.sin(radians(2 * ecliptic_lon))
    )
    declination = math.asin(math.sin(radians(ecliptic_lon)) * math.sin(radians(23.4397)))
    cos_omega = (
        math.sin(radians(-0.833)) - math.sin(radians(latitude)) * math.sin(declination)
    ) / (math.cos(radians(latitude)) * math.cos(declination))
    if not -1.0 <= cos_omega <= 1.0:
        return None
    return _jd_to_datetime(transit - math.degrees(math.acos(cos_omega)) / 360.0)


def sunrise_window(now: dt.datetime, latitude: float, longitude: float) -> dt.datetime:
    candidates = []
    for offset in (-1, 0, 1):
        value = _sunrise_utc(now.date() + dt.timedelta(days=offset), latitude, longitude)
        if value is not None:
            candidates.append(value.astimezone(TZ))
    if not candidates:
        raise RuntimeError("no sunrise at this site and date")
    return min(candidates, key=lambda item: abs((item - now).total_seconds()))


async def check_mount(port: int, driver: str | None) -> dict:
    """Read mount state; if the driver is not connected, select+connect it via the Agent."""
    out: dict = {}
    client = IndigoClient(HOST, port)
    try:
        await client.connect()
        state = await read_mount_state(client)
        out["driver"] = state.get("driver")
        out["connected"] = state.get("connected")
        if state.get("connected") is not True:
            attempt = await ensure_mount_connected(client, driver)
            out["mounted_steps"] = attempt.get("steps") or []
            out["mount_error"] = attempt.get("error")
            state = await read_mount_state(client)
            out["driver"] = state.get("driver") or out.get("driver")
            out["connected"] = state.get("connected")
        out["park"] = state.get("park")
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {str(exc)[:150]}"
    finally:
        try:
            await client.disconnect()
        except Exception:  # noqa: BLE001
            pass
    return out


def run_check(port: int, driver: str | None, timeout: float = 150.0) -> dict:
    try:
        return asyncio.run(asyncio.wait_for(check_mount(port, driver), timeout))
    except asyncio.TimeoutError:
        return {"error": f"超时（{int(timeout)} 秒）"}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {str(exc)[:150]}"}


def evaluate(name: str, port: int | None, port_err: str | None, res: dict) -> dict:
    if port is None:
        return {"name": name, "status": "offline", "parked": False,
                "detail": f"取不到 INDIGO 端口（{port_err or '设备离线或代理未就绪'}）"}
    if res.get("error"):
        return {"name": name, "status": "error", "parked": False,
                "detail": f"连接 INDIGO 失败：{res['error']}"}
    driver = res.get("driver")
    mounted = bool(res.get("mounted_steps"))
    if res.get("connected") is not True:
        reason = res.get("mount_error") or "Mount Agent 未选中赤道仪驱动"
        return {"name": name, "status": "unknown", "parked": False,
                "detail": f"赤道仪未连接（{reason}）"}
    park = res.get("park") or {}
    if "PARKED" not in park:
        return {"name": name, "status": "unknown", "parked": False,
                "detail": f"赤道仪 {driver} 已连接但读不到 MOUNT_PARK"}
    if park.get("PARKED") is True:
        detail = f"赤道仪 {driver} 已连接"
        if mounted:
            detail += "（本次已按配置表挂载驱动）"
        return {"name": name, "status": "parked", "parked": True, "detail": detail}
    return {"name": name, "status": "unparked", "parked": False,
            "detail": f"赤道仪 {driver} 未 Park（UNPARKED={park.get('UNPARKED')}）"}


def render(now: dt.datetime, sunrise: dt.datetime, entries: list[dict]) -> str:
    total = len(entries)
    parked = sum(1 for e in entries if e["status"] == "parked")
    lines = []
    if parked < total:
        lines.append("@所有人")
    lines.append("远程台日出 Park 状态检查")
    lines.append(f"检查时间：{now:%Y-%m-%d %H:%M:%S} UTC+08:00")
    lines.append(f"双子台当地日出：{sunrise:%Y-%m-%d %H:%M:%S} UTC+08:00")
    if parked == total:
        summary = f"结论：{total} 台全部确认已 Park。"
    else:
        bad = "、".join(
            f"{e['name']}（{STATUS_LABEL[e['status']].split(' ', 1)[1]}）"
            for e in entries if e["status"] != "parked"
        )
        summary = f"结论：{total} 台中 {parked} 台确认已 Park，{total - parked} 台需人工确认：{bad}。"
    lines.append(summary)
    lines.append("")
    lines.append("| 设备 | 结论 | 说明 |")
    lines.append("| --- | --- | --- |")
    for e in entries:
        lines.append(f"| {e['name']} | {STATUS_LABEL[e['status']]} | {e['detail']} |")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Observatory sunrise park status report")
    parser.add_argument("--state", default=str(STATE))
    parser.add_argument("--devices", default=str(DEVICES_FILE))
    args = parser.parse_args(argv)

    now = dt.datetime.now(TZ)
    state_path = Path(args.state)
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except Exception:  # noqa: BLE001
            state = {}
    if state.get("reported_date") == now.date().isoformat():
        return
    config = json.loads(Path(args.devices).read_text())
    devices = config["devices"]
    ports: dict[str, int | None] = {}
    port_errors: dict[str, str | None] = {}
    for d in devices:
        port, err = device_port(d["nova_id"])
        ports[d["name"]] = port
        port_errors[d["name"]] = err
    sunrise = sunrise_window(now, DEFAULT_LAT, DEFAULT_LON)
    entries = []
    for d in devices:
        name = d["name"]
        port = ports.get(name)
        if port is None:
            entries.append(evaluate(name, None, port_errors.get(name), {}))
            continue
        res = run_check(port, d.get("mount_driver"))
        entries.append(evaluate(name, port, None, res))
    print(render(now, sunrise, entries))
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"reported_date": now.date().isoformat()}, ensure_ascii=False))


if __name__ == "__main__":
    main()

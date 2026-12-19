#!/usr/bin/env python3
"""检查远程台设备在线/赤道仪连接状态，必要时按设备配置表挂载赤道仪驱动后读取状态。

设备配置表：``scripts/observatory_devices.json``（name / nova_id / mount_driver）。
每个设备流程：
  1. Nova ``GET /devices/{nova_id}/indigo-port`` 判定在线（404/409 → 离线）
  2. 用 indigo-mcp 的 IndigoClient 连 ``nova.arcblue.net:<indigo_port>``
  3. 读 ``Mount Agent.FILTER_MOUNT_LIST`` 和 ``<driver>.CONNECTION`` 判断是否已接驱动
  4. 没接时按表里 ``mount_driver`` 走 Mount Agent 选择驱动 → 连接 → 回读
     CONNECTED=True（底层直接连上但 Agent 没选中的，先断开再走 Agent）
  5. 读 ``Mount Agent.MOUNT_PARK`` 报告 PARKED / UNPARKED

用法：
    python3 scripts/mount_park_check.py            # 人读文本
    python3 scripts/mount_park_check.py --json     # 机器可读
    python3 scripts/mount_park_check.py --no-connect   # 只读，不尝试连接
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from indigo_mcp.client import IndigoClient  # noqa: E402
from indigo_mcp.mount_connect import ensure_mount_connected, read_mount_state  # noqa: E402

NOVA = "https://nova.arcblue.net/api/v1/admin"
DEFAULT_DEVICES = Path(__file__).resolve().parent / "observatory_devices.json"
HOST = "nova.arcblue.net"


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
    request = urllib.request.Request(NOVA + path, headers={"Authorization": "Bearer " + nova_token()})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def device_port(nova_id: str, attempts: int = 3, delay: float = 4.0) -> tuple[int | None, str | None]:
    """Return (port, error) — port is None when the device proxy is absent (offline)."""
    last = None
    for i in range(attempts):
        try:
            port = nova_get(f"/devices/{nova_id}/indigo-port").get("indigo_port")
            if port:
                return int(port), None
            last = "no indigo_port in response"
        except Exception as exc:  # 404 DEVICE_PROXY_NOT_FOUND when offline, 409 when proxy busy
            last = f"{type(exc).__name__}: {getattr(exc, 'code', '') or exc}"
            if i + 1 < attempts:
                time.sleep(delay)
    return None, last


async def check_device(port: int, driver: str | None, connect: bool) -> dict:
    piece: dict = {"port": port}
    client = IndigoClient(HOST, port)
    try:
        await client.connect()
        state = await read_mount_state(client)
        piece["before"] = {
            "selected": state.get("selected"),
            "driver": state.get("driver"),
            "connected": state.get("connected"),
        }
        if connect and state.get("connected") is not True:
            attempt = await ensure_mount_connected(client, driver)
            piece["connect"] = attempt
            state = await read_mount_state(client)
        piece["after"] = state
    except Exception as exc:
        piece["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass
    return piece


def describe(device: dict, result: dict) -> str:
    name = device["name"]
    if result.get("port") is None:
        return f"- {name}: 离线（取不到 INDIGO 端口：{result.get('port_error')}）"
    piece = result.get("piece") or {}
    if piece.get("error"):
        return f"- {name}: 在线（端口 {piece['port']}）但检查失败：{piece['error']}"
    after = piece.get("after") or {}
    if after.get("error"):
        return f"- {name}: 在线（端口 {piece['port']}）但读取 Mount Agent 失败：{after['error']}"
    driver = after.get("driver")
    connected = after.get("connected")
    attempt = piece.get("connect") or {}
    if connected is True:
        line = f"- {name}: 在线（端口 {piece['port']}）｜赤道仪 {driver} 已连接"
        if attempt.get("steps"):
            line += f"（本次已挂载：{' → '.join(attempt['steps'])}）"
    elif connected is False and attempt:
        line = (f"- {name}: 在线（端口 {piece['port']}）｜赤道仪未连接，尝试挂载失败："
                f"{attempt.get('error') or 'connection not confirmed'}")
    else:
        sel = after.get("selected") or []
        line = f"- {name}: 在线（端口 {piece['port']}）｜赤道仪未连接（选中={sel or '无'}）"
    park = after.get("park")
    if isinstance(park, dict):
        line += f"｜PARKED={park.get('PARKED')}, UNPARKED={park.get('UNPARKED')}"
    else:
        line += "｜读不到 MOUNT_PARK"
    return line


def main() -> int:
    parser = argparse.ArgumentParser(description="Check observatory mounts and ensure the driver is connected.")
    parser.add_argument("--devices", default=str(DEFAULT_DEVICES))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--no-connect", action="store_true", help="only read, do not select/connect drivers")
    parser.add_argument("--only", action="append", help="limit to device name (repeatable)")
    args = parser.parse_args()

    config = json.loads(Path(args.devices).read_text())
    devices = config["devices"]
    if args.only:
        wanted = set(args.only)
        devices = [d for d in devices if d["name"] in wanted]

    results = []
    for device in devices:
        port, err = device_port(device["nova_id"])
        entry = {"name": device["name"], "nova_id": device["nova_id"], "port": port, "port_error": err}
        if port is not None:
            try:
                entry["piece"] = asyncio.run(
                    asyncio.wait_for(check_device(port, device.get("mount_driver"), not args.no_connect), 150)
                )
            except asyncio.TimeoutError:
                entry["piece"] = {"port": port, "error": "timeout after 150s"}
        results.append((device, entry))

    if args.json:
        print(json.dumps([
            {"name": e["name"], "nova_id": e["nova_id"], "port": e["port"], "port_error": e["port_error"],
             **({"result": e["piece"]} if "piece" in e else {})}
            for _, e in results
        ], ensure_ascii=False, indent=2, default=str))
        return 0

    for device, entry in results:
        print(describe(device, entry))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Read-only mount and observation status reporting."""
from __future__ import annotations

import asyncio
import math
from datetime import datetime, timezone
from typing import Any

from .client import IndigoClient


async def inspect_mount_status(client: IndigoClient, agent: str = "Mount Agent") -> dict[str, Any]:
    report: dict[str, Any] = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "selected_mount": None,
        "observations": {},
        "missing": [],
        "warnings": [],
        "mechanical_safety_verified": False,
        "note": "Read-only observations, not a motion authorization or mechanical safety assessment.",
    }

    async def read(device: str, name: str) -> dict[str, Any]:
        key = f"{device}.{name}"
        try:
            props = await asyncio.wait_for(
                client.request_and_collect(device=device, prop_name=name, collect_timeout=3), 5
            )
        except (OSError, ValueError, asyncio.TimeoutError) as exc:
            report["warnings"].append(f"{key}: query failed ({type(exc).__name__})")
            props = []
        if not props or not props[-1].items:
            report["missing"].append(key)
            if props and props[-1].state.value != "Ok":
                report["warnings"].append(f"{key}: {props[-1].state.value}")
            return {}
        latest = props[-1]
        if latest.state.value != "Ok":
            report["warnings"].append(f"{key}: {latest.state.value}")
        values = {item.name: item.value for item in latest.items}
        report["observations"][key] = {
            "state": latest.state.value, "items": values,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        return values

    selection = await read(agent, "FILTER_MOUNT_LIST")
    selected = [name for name, value in selection.items() if name != "NONE" and value is True]
    if len(selected) == 1 and selection.get("NONE") is False:
        report["selected_mount"] = selected[0]
        connection = await read(selected[0], "CONNECTION")
        if connection.get("CONNECTED") is not True or connection.get("DISCONNECTED") is not False:
            report["warnings"].append(f"{selected[0]}.CONNECTION: connection not confirmed")
    else:
        report["warnings"].append(f"{agent}.FILTER_MOUNT_LIST: ambiguous or absent selection")

    coords = await read(agent, "MOUNT_EQUATORIAL_COORDINATES")
    ra, dec = coords.get("RA"), coords.get("DEC")
    if not (type(ra) in (int, float) and type(dec) in (int, float)
            and math.isfinite(ra) and math.isfinite(dec) and 0 <= ra <= 24 and -90 <= dec <= 90):
        report["warnings"].append(f"{agent}.MOUNT_EQUATORIAL_COORDINATES: invalid coordinates")
    for name, first, second in (("MOUNT_PARK", "PARKED", "UNPARKED"),
                                 ("MOUNT_TRACKING", "ON", "OFF")):
        values = await read(agent, name)
        if type(values.get(first)) is not bool or type(values.get(second)) is not bool or values[first] == values[second]:
            report["warnings"].append(f"{agent}.{name}: state not confirmed")
    for device in ("Imager Agent", "Guider Agent", "Plate Solve Agent"):
        await read(device, "AGENT_START_PROCESS")
    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    return report

"""Read / restore the mount driver selected on a Mount Agent.

INDIGO 的 ``Mount Agent`` 只有在从 ``FILTER_MOUNT_LIST`` 选中并连接了某个赤道仪
驱动后才会代理出 ``MOUNT_PARK``、``MOUNT_TRACKING`` 等属性；驱动未连接时这些属性
根本不存在。本模块封装“先读状态、必要时按给定驱动名通过 Agent 选择并连接、再回读”
的流程（只选择/连接驱动，不发送任何转向、Park、时间修改命令）。
"""

from __future__ import annotations

import asyncio

MOUNT_AGENT = "Mount Agent"


async def _read(client, device: str, name: str, timeout: float = 3.0):
    """Return the latest Property for device.name / None when missing."""
    try:
        props = await asyncio.wait_for(
            client.request_and_collect(device=device, prop_name=name, collect_timeout=timeout),
            timeout + 5,
        )
    except (OSError, ValueError, asyncio.TimeoutError):
        return None
    return props[-1] if props else None


def _values(prop) -> dict:
    return {item.name: item.value for item in prop.items} if prop else {}


def resolve_driver(filt: dict, preferred: str | None) -> tuple[str | None, list[str]]:
    """Pick which ``FILTER_MOUNT_LIST`` entry to use.

    Returns ``(driver, notes)``. Exact configured name wins; otherwise a single
    candidate or a keyword (synscan / lx200) match is used so a slightly
    different configured label still resolves. ``driver`` is None when ambiguous.
    """
    notes: list[str] = []
    candidates = [k for k in filt if k != "NONE"]
    if preferred and preferred in filt:
        return preferred, notes
    if preferred:
        low = preferred.lower()
        token = "synscan" if "synscan" in low else ("lx200" if "lx200" in low else None)
        matches = [c for c in candidates if token and token in c.lower()]
        if len(matches) == 1:
            notes.append(f"configured driver {preferred!r} not in list; matched {matches[0]!r}")
            return matches[0], notes
        if len(candidates) == 1:
            notes.append(f"configured driver {preferred!r} not in list; single candidate {candidates[0]!r}")
            return candidates[0], notes
        return None, notes + [f"configured driver {preferred!r} not in list: {candidates}"]
    if len(candidates) == 1:
        return candidates[0], notes
    return None, notes + [f"no driver configured and list has candidates: {candidates}"]


async def read_mount_state(client, agent: str = MOUNT_AGENT) -> dict:
    """Read Mount Agent selection, driver connection and park state (read-only)."""
    result: dict = {
        "agent": agent,
        "list": {},
        "selected": [],
        "driver": None,
        "connected": None,
        "park": None,
    }
    prop = await _read(client, agent, "FILTER_MOUNT_LIST")
    if prop is None:
        result["error"] = f"{agent}.FILTER_MOUNT_LIST missing"
        return result
    items = _values(prop)
    result["list"] = items
    result["selected"] = [k for k, v in items.items() if k != "NONE" and v is True]
    if len(result["selected"]) == 1 and items.get("NONE") is False:
        driver = result["selected"][0]
        result["driver"] = driver
        conn = await _read(client, driver, "CONNECTION")
        result["connected"] = _values(conn).get("CONNECTED")
    park = await _read(client, agent, "MOUNT_PARK")
    if park is not None:
        result["park"] = _values(park)
    return result


async def _wait_switch(client, device: str, name: str, expect: dict, timeout: float):
    """Poll device.name until expect items match (True) or state becomes Alert."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    state = None
    values: dict = {}
    while loop.time() < deadline:
        prop = await _read(client, device, name)
        if prop is not None:
            state = prop.state.value
            values = _values(prop)
            if all(values.get(k) is v for k, v in expect.items()):
                return True, state, values
            if state == "Alert":
                return False, state, values
        await asyncio.sleep(1.0)
    return False, state, values


async def ensure_mount_connected(
    client,
    driver: str | None = None,
    agent: str = MOUNT_AGENT,
    select_timeout: float = 20.0,
    connect_timeout: float = 40.0,
) -> dict:
    """Make sure the mount driver is selected on the Agent and connected.

    Order matters: an underlying driver connected outside the Agent must be
    disconnected first, then selected in ``FILTER_MOUNT_LIST``, then connected
    via the driver's own ``CONNECTION`` switch.
    """
    report: dict = {"agent": agent, "requested_driver": driver, "steps": [], "notes": [], "ok": False}
    prop = await _read(client, agent, "FILTER_MOUNT_LIST")
    if prop is None:
        report["error"] = f"{agent}.FILTER_MOUNT_LIST missing"
        return report
    items = _values(prop)
    selected = [k for k, v in items.items() if k != "NONE" and v is True]
    chosen, notes = resolve_driver(items, driver)
    report["notes"].extend(notes)
    if chosen is None and len(selected) == 1:
        chosen = selected[0]
    if chosen is None:
        report["error"] = f"cannot resolve mount driver from {items}"
        return report
    report["driver"] = chosen

    conn_before = _values(await _read(client, chosen, "CONNECTION"))
    report["connected_before"] = conn_before.get("CONNECTED")

    # 底层驱动被直接连上但 Agent 没选中它：先断开，再由 Agent 选并连接。
    if conn_before.get("CONNECTED") is True and chosen not in selected:
        await client.set_switch(chosen, "CONNECTION", {"DISCONNECTED": True})
        report["steps"].append(f"disconnect {chosen}.CONNECTION (connected without Agent selection)")
        ok, state, _ = await _wait_switch(client, chosen, "CONNECTION", {"CONNECTED": False}, connect_timeout)
        if not ok:
            report["error"] = f"{chosen}.CONNECTION still connected (state={state})"
            return report

    if not (len(selected) == 1 and selected[0] == chosen and items.get("NONE") is False):
        await client.set_switch(agent, "FILTER_MOUNT_LIST", {chosen: True})
        report["steps"].append(f"select {agent}.FILTER_MOUNT_LIST={chosen}")
        ok, state, values = await _wait_switch(
            client, agent, "FILTER_MOUNT_LIST", {chosen: True, "NONE": False}, select_timeout
        )
        if not ok:
            report["error"] = f"{agent}.FILTER_MOUNT_LIST not confirmed (state={state}, {values})"
            return report

    conn = _values(await _read(client, chosen, "CONNECTION"))
    if conn.get("CONNECTED") is not True:
        await client.set_switch(chosen, "CONNECTION", {"CONNECTED": True})
        report["steps"].append(f"connect {chosen}.CONNECTION=CONNECTED")
        ok, state, values = await _wait_switch(
            client, chosen, "CONNECTION", {"CONNECTED": True}, connect_timeout
        )
        report["connected_after"] = values.get("CONNECTED")
        if not ok:
            report["error"] = f"{chosen}.CONNECTION not confirmed (state={state}, {values})"
            return report

    park = _values(await _read(client, agent, "MOUNT_PARK"))
    report["park"] = park or None
    report["ok"] = True
    return report

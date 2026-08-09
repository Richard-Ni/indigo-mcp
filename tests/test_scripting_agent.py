"""End-to-end tests for the Scripting Agent MCP tools against a mock INDIGO server.

The mock reproduces the wire behaviour of indigo_agent_scripting (Duktape):
  - getProperties -> defTextVector/defSwitchVector definitions
  - newTextVector ADD_SCRIPT  -> Busy -> define SCRIPT_<n> -> Ok / Alert
  - newSwitchVector EXECUTE_SCRIPT -> Busy -> message -> Ok
  - newTextVector RUN_SCRIPT  -> Busy -> message -> Ok
  - newTextVector DELETE_SCRIPT -> Busy -> Ok
"""

import asyncio
import json

import pytest

from indigo_mcp.client import IndigoClient
from indigo_mcp.tools import handle_tool

AGENT = "Scripting Agent"


async def _call(client, name: str, args: dict) -> str:
    """Call an MCP tool handler and return its text payload."""
    result = await handle_tool(client, name, args)
    return result[0].text


def _msg(obj: dict) -> bytes:
    return (json.dumps(obj) + "\n").encode()


def _def_text(name, items, label="", state="Ok", group="Scripts"):
    return {
        "defTextVector": {
            "device": AGENT,
            "name": name,
            "group": group,
            "label": label,
            "state": state,
            "perm": "rw",
            "items": [{"name": k, "label": k, "value": v} for k, v in items.items()],
        }
    }


def _def_switch(name, items, state="Ok"):
    return {
        "defSwitchVector": {
            "device": AGENT,
            "name": name,
            "group": "Main Control",
            "label": name,
            "state": state,
            "perm": "rw",
            "rule": "OneOfMany",
            "items": [
                {"name": n, "label": lbl, "value": val} for n, lbl, val in items
            ],
        }
    }


def _set_text(name, items, state):
    return {
        "setTextVector": {
            "device": AGENT,
            "name": name,
            "state": state,
            "items": [{"name": k, "value": v} for k, v in items.items()],
        }
    }


def _set_switch(name, items, state):
    return {
        "setSwitchVector": {
            "device": AGENT,
            "name": name,
            "state": state,
            "items": [{"name": n, "value": v} for n, v in items],
        }
    }


def _message(text: str) -> dict:
    return {"message": text}


class MockScriptingServer:
    """Minimal INDIGO server speaking only the agent_scripting surface."""

    def __init__(self):
        self.scripts: dict[str, str] = {"hello": "indigo_send_message('hi from hello')"}
        self.exec_log: list[str] = []

    # ── protocol handlers ───────────────────────────────────────────────

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            while True:
                line = await reader.readline()
                if not line:
                    break
                data = json.loads(line)
                if "getProperties" in data:
                    await self._on_get_properties(writer)
                elif "newTextVector" in data:
                    await self._on_text(data["newTextVector"], writer)
                elif "newSwitchVector" in data:
                    await self._on_switch(data["newSwitchVector"], writer)
        finally:
            writer.close()

    async def _on_get_properties(self, writer):
        for b in self._definitions():
            writer.write(b)
        await writer.drain()

    async def _on_text(self, payload, writer):
        name = payload["name"]
        items = {i["name"]: i["value"] for i in payload["items"]}
        if name == "AGENT_SCRIPTING_ADD_SCRIPT":
            writer.write(_msg(_set_text(name, items, "Busy")))
            if items["NAME"] in self.scripts:
                writer.write(_msg(_set_text(name, items, "Alert")))
            else:
                self.scripts[items["NAME"]] = items["SCRIPT"]
                for b in self._script_def(items["NAME"]):
                    writer.write(b)
                writer.write(_msg(_set_text(name, items, "Ok")))
        elif name == "AGENT_SCRIPTING_RUN_SCRIPT":
            writer.write(_msg(_set_text(name, items, "Busy")))
            writer.write(_msg(_message("executing inline script: " + items["SCRIPT"])))
            writer.write(_msg(_set_text(name, items, "Ok")))
        elif name == "AGENT_SCRIPTING_DELETE_SCRIPT":
            writer.write(_msg(_set_text(name, items, "Busy")))
            self.scripts.pop(items["NAME"], None)
            writer.write(_msg(_set_text(name, items, "Ok")))
        await writer.drain()

    async def _on_switch(self, payload, writer):
        name = payload["name"]
        if name == "AGENT_SCRIPTING_EXECUTE_SCRIPT":
            on = [i["name"] for i in payload["items"] if i["value"]]
            writer.write(_msg(_set_switch(name, [(i["name"], i["value"]) for i in payload["items"]], "Busy")))
            for slot in on:
                script_name = self._slot_label(slot)
                if script_name:
                    self.exec_log.append(script_name)
                    writer.write(_msg(_message(f"executing script '{script_name}'")))
            writer.write(_msg(_set_switch(name, [(i["name"], False) for i in payload["items"]], "Ok")))
        await writer.drain()

    # ── helpers ─────────────────────────────────────────────────────────

    def _slot_label(self, slot: str) -> str | None:
        idx = slot.replace("AGENT_SCRIPTING_SCRIPT_", "")
        if idx.isdigit():
            names = list(self.scripts)
            i = int(idx)
            if i < len(names):
                return names[i]
        return None

    def _definitions(self):
        out = [
            _def_text(
                "AGENT_SCRIPTING_ADD_SCRIPT",
                {"NAME": "", "SCRIPT": ""},
                label="Add script",
                group="Main Control",
            ),
            _def_text(
                "AGENT_SCRIPTING_RUN_SCRIPT",
                {"SCRIPT": ""},
                label="Run script",
                group="Main Control",
            ),
            _def_text(
                "AGENT_SCRIPTING_DELETE_SCRIPT",
                {"NAME": ""},
                label="Delete script",
                group="Main Control",
            ),
            _def_switch(
                "AGENT_SCRIPTING_EXECUTE_SCRIPT",
                [
                    (f"AGENT_SCRIPTING_SCRIPT_{i}", name, False)
                    for i, name in enumerate(self.scripts)
                ],
            ),
        ]
        for i, (sname, src) in enumerate(self.scripts.items()):
            out.append(
                _def_text(
                    f"AGENT_SCRIPTING_SCRIPT_{i}",
                    {"NAME": sname, "SCRIPT": src},
                    label=sname,
                )
            )
        return [_msg(o) for o in out]

    def _script_def(self, script_name: str):
        idx = list(self.scripts).index(script_name)
        return [_msg(_def_text(f"AGENT_SCRIPTING_SCRIPT_{idx}", {"NAME": script_name, "SCRIPT": self.scripts[script_name]}, label=script_name))]


@pytest.fixture
async def server_and_client():
    server = MockScriptingServer()
    srv = await asyncio.start_server(server.handle_client, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    client = IndicoClient = IndigoClient("127.0.0.1", port)
    await client.connect()
    try:
        yield server, client
    finally:
        await client.disconnect()
        srv.close()
        await srv.wait_closed()


@pytest.mark.asyncio
async def test_script_upload(server_and_client):
    server, client = server_and_client
    out = await _call(client, "indigo_script_upload", {
        "agent_device": AGENT,
        "name": "myseq",
        "script": "var s = new Sequence('demo'); s.expose(10); s.start();",
    })
    import json
    result = json.loads(out)
    assert result["uploaded"] == "myseq"
    assert result["slot"] == "AGENT_SCRIPTING_SCRIPT_1"
    assert "myseq" in server.scripts


@pytest.mark.asyncio
async def test_script_upload_duplicate(server_and_client):
    server, client = server_and_client
    out = await _call(client, "indigo_script_upload", {
        "agent_device": AGENT,
        "name": "hello",
        "script": "x",
    })
    import json
    result = json.loads(out)
    assert result["uploaded"] == "hello"
    # Rejected: ADD_SCRIPT went Alert, existing script untouched.
    assert result["states"][-1]["state"] == "Alert"
    assert server.scripts["hello"] == "indigo_send_message('hi from hello')"


@pytest.mark.asyncio
async def test_script_list(server_and_client):
    _, client = server_and_client
    out = await _call(client, "indigo_script_list", {"agent_device": AGENT})
    import json
    result = json.loads(out)
    assert result["count"] == 1
    assert result["scripts"][0]["name"] == "hello"
    assert result["scripts"][0]["slot"] == "AGENT_SCRIPTING_SCRIPT_0"
    assert result["scripts"][0]["script_length"] > 0


@pytest.mark.asyncio
async def test_script_execute(server_and_client):
    server, client = server_and_client
    out = await _call(client, "indigo_script_execute", {
        "agent_device": AGENT,
        "name": "hello",
    })
    import json
    result = json.loads(out)
    assert result["executed"] == "hello"
    assert server.exec_log == ["hello"]
    assert result["states"][-1]["state"] == "Ok"


@pytest.mark.asyncio
async def test_script_execute_not_found(server_and_client):
    _, client = server_and_client
    out = await _call(client, "indigo_script_execute", {
        "agent_device": AGENT,
        "name": "nope",
    })
    assert "not found" in out


@pytest.mark.asyncio
async def test_script_run(server_and_client):
    _, client = server_and_client
    out = await _call(client, "indigo_script_run", {
        "agent_device": AGENT,
        "script": "indigo_send_message('hello world')",
    })
    import json
    result = json.loads(out)
    assert result["states"][-1]["state"] == "Ok"
    assert any("executing inline script" in m for m in result["messages"])


@pytest.mark.asyncio
async def test_script_delete(server_and_client):
    server, client = server_and_client
    out = await _call(client, "indigo_script_delete", {
        "agent_device": AGENT,
        "name": "hello",
    })
    import json
    result = json.loads(out)
    assert result["deleted"] == "hello"
    assert result["states"][-1]["state"] == "Ok"
    assert "hello" not in server.scripts


@pytest.mark.asyncio
async def test_script_monitor(server_and_client):
    server, client = server_and_client
    # start an execution first (fire into a background task is not needed:
    # the mock pushes messages only on request, so monitor just samples state)
    out = await _call(client, "indigo_script_monitor", {
        "agent_device": AGENT,
        "timeout": 1.0,
        "watch": "CCD_EXPOSURE",
    })
    import json
    result = json.loads(out)
    assert result["monitored_device"] == AGENT
    assert isinstance(result["execute_states"], list)
    assert isinstance(result["messages"], list)
    # getProperties pushed at least the EXECUTE_SCRIPT definition
    assert any(s["name"] == "AGENT_SCRIPTING_EXECUTE_SCRIPT" for s in result["execute_states"])

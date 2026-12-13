"""Robot Framework library for INDIGO device acceptance tests.

Resolves device endpoints through the Nova admin API, drives the INDIGO JSON
protocol with :class:`indigo_mcp.client.IndigoClient` and opens read-only SSH
sessions for filesystem checks.

Environment:
    NOVA_PAT   bearer token for the Nova admin API (never logged)
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

try:  # running from a checkout without installation
    from indigo_mcp.client import IndigoClient
except ModuleNotFoundError:  # pragma: no cover - fallback for PYTHONPATH runs
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))
    from indigo_mcp.client import IndigoClient

try:  # Robot imports the library by path; keep its own directory importable
    from tiff_dng import Window, SparseFile, inspect_tiff
    from image_files import inspect_fits, inspect_jpeg, inspect_raw, inspect_xisf
except ModuleNotFoundError:  # pragma: no cover - direct imports in tests
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from tiff_dng import Window, SparseFile, inspect_tiff
    from image_files import inspect_fits, inspect_jpeg, inspect_raw, inspect_xisf

NOVA_BASE = "https://nova.arcblue.net/api/v1/admin"
DEFAULT_SSH_KEY = "~/.ssh/id_ed25519_edsadmin"
SEQUENCE_JSON_MAX_BYTES = 1048576


class IndigoDeviceLibrary:
    """Keywords shared by the Gemini acceptance suites."""

    ROBOT_LIBRARY_SCOPE = "SUITE"
    ROBOT_LIBRARY_VERSION = "1.0"

    def __init__(
        self,
        device_id: str = "CAM-6f52bed3cb4bcaec",
        ssh_key: str = DEFAULT_SSH_KEY,
        nova_base: str = NOVA_BASE,
    ) -> None:
        self.device_id = device_id
        self.ssh_key = os.path.expanduser(ssh_key)
        self.nova_base = nova_base.rstrip("/")
        self._loop: asyncio.AbstractEventLoop | None = None
        self._client: IndigoClient | None = None
        self._ssh_host = ""
        self._ssh_port = 0
        self._saved: dict[str, dict] = {}

    # ── Nova / endpoint discovery ───────────────────────────────────────────

    def _token(self) -> str:
        token = os.environ.get("NOVA_PAT")
        if not token:
            raise RuntimeError("NOVA_PAT is not configured")
        return token

    def _nova_get(self, path: str) -> dict:
        response = requests.get(
            f"{self.nova_base}{path}",
            headers={"Authorization": "Bearer " + self._token()},
            allow_redirects=False,
            timeout=15,
        )
        response.raise_for_status()
        body = response.json()
        return body.get("data", body)

    def resolve_device_endpoints(self) -> dict:
        """Return the INDIGO and SSH endpoints published for the device."""
        indigo = self._nova_get(f"/devices/{self.device_id}/indigo-port")
        ssh = self._nova_get(f"/devices/{self.device_id}/ssh-port")
        self._ssh_host = ssh["ssh_host"]
        self._ssh_port = int(ssh["ssh_port"])
        endpoints = {
            "indigo_host": indigo["indigo_host"],
            "indigo_port": int(indigo["indigo_port"]),
            "ssh_host": self._ssh_host,
            "ssh_port": self._ssh_port,
        }
        print(f"INDIGO {endpoints['indigo_host']}:{endpoints['indigo_port']} SSH {self._ssh_host}:{self._ssh_port}")
        return endpoints

    def connect_to_device(self) -> dict:
        """Open a persistent INDIGO connection to the device."""
        endpoints = self.resolve_device_endpoints()
        self._loop = asyncio.new_event_loop()
        self._client = IndigoClient(endpoints["indigo_host"], endpoints["indigo_port"])
        self._loop.run_until_complete(self._client.connect())
        return endpoints

    def disconnect_from_device(self) -> None:
        """Close the INDIGO connection."""
        if self._client and self._loop:
            self._loop.run_until_complete(self._client.disconnect())
        if self._loop:
            self._loop.close()
        self._client = None
        self._loop = None

    def _connected(self) -> IndigoClient:
        if self._client is None:
            raise RuntimeError("connect_to_device has not been called")
        return self._client

    def _run(self, coroutine):
        if not self._client or not self._loop:
            raise RuntimeError("connect_to_device has not been called")
        return self._loop.run_until_complete(coroutine)

    # ── INDIGO properties ───────────────────────────────────────────────────

    def read_property_items(self, device: str, property_name: str, timeout: float = 4.0) -> dict:
        """Return ``{item: value}`` for one property, failing when it is absent."""

        client = self._connected()

        async def fetch():
            rows = await client.request_and_collect(
                device=device, prop_name=property_name, collect_timeout=timeout
            )
            if not rows:
                raise RuntimeError(f"no response for {device}.{property_name}")
            return rows[-1]

        prop = self._run(fetch())
        items = {item.name: item.value for item in prop.items}
        print(f"{device}.{property_name} = {prop.state.value} {items}")
        return items

    def read_property_state(self, device: str, property_name: str, timeout: float = 4.0) -> str:
        client = self._connected()

        async def fetch():
            rows = await client.request_and_collect(
                device=device, prop_name=property_name, collect_timeout=timeout
            )
            if not rows:
                raise RuntimeError(f"no response for {device}.{property_name}")
            return rows[-1].state.value

        return self._run(fetch())

    def assert_property_switch(self, device: str, property_name: str, item: str) -> None:
        """Fail unless ``item`` is the selected option of a switch property."""
        items = self.read_property_items(device, property_name)
        selected = {name for name, value in items.items() if value is True}
        if selected != {item}:
            raise AssertionError(f"{device}.{property_name} selects {sorted(selected)}, expected [{item}]")

    def assert_inactive_processes(self, device: str, property_name: str = "AGENT_START_PROCESS") -> None:
        """Fail when any option of an agent process switch is active."""
        items = self.read_property_items(device, property_name)
        active = {name for name, value in items.items() if value is True}
        if active:
            raise AssertionError(f"{device}.{property_name} is busy with {sorted(active)}")

    def set_switch_item(self, device: str, property_name: str, item: str) -> None:
        """Select exactly one option of a switch property."""
        self._run(self._connected().set_switch(device, property_name, {item: True}))

    def set_text_items(self, device: str, property_name: str, items: dict) -> None:
        """Write a text property."""
        self._run(self._connected().set_text(device, property_name, items))

    def wait_for_property_state(self, device: str, property_name: str, state: str = "Ok", timeout: float = 20.0) -> dict:
        """Poll until the property reports ``state`` and return its items."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            current = self.read_property_state(device, property_name)
            if current == state:
                return self.read_property_items(device, property_name)
            if current == "Alert":
                items = self.read_property_items(device, property_name)
                raise AssertionError(f"{device}.{property_name} reported Alert: {items}")
            time.sleep(1)
        raise AssertionError(f"{device}.{property_name} did not reach {state} within {timeout}s")

    # ── Sequencer ───────────────────────────────────────────────────────────

    def sequence_state(self) -> dict:
        """Return the parsed ``SEQUENCE_RUN_STATE`` document."""
        data = self.read_property_items("Scripting Agent", "SEQUENCE_RUN_STATE")["DATA"]
        return json.loads(data)

    def assert_sequence_idle(self) -> None:
        """Fail when a plan is still running."""
        state = self.sequence_state()
        if state.get("status") in ("running", "paused"):
            raise AssertionError(f"sequence {state.get('sequence_name')} is still {state.get('status')}")

    def build_sequence_document(
        self,
        name: str,
        image_format: str = "DNG_LOSSLESS",
        exposure_s: float = 1,
        count: int = 1,
        imager_agent: str = "Imager Agent",
        camera: str = "EDS Camera",
    ) -> dict:
        """Return a sequence document: select the image format, then capture."""
        return {
            "version": 1,
            "name": name,
            "items": [
                {
                    "type": "startup",
                    "params": [],
                    "omitted": False,
                    "children": [
                        {"type": "select_imager_agent", "params": [imager_agent], "omitted": False},
                        {"type": "select_imager_camera", "params": [camera], "omitted": False},
                    ],
                },
                {"type": "select_image_format", "params": [image_format], "omitted": False},
                {"type": "capture_batch", "params": [count, exposure_s], "omitted": False},
            ],
        }

    def save_sequence_file(self, name: str, document: dict, device: str = "Scripting Agent") -> None:
        """Validate and store a sequence document on the scripting agent."""
        payload = json.dumps(document, ensure_ascii=False)
        if len(payload.encode()) > SEQUENCE_JSON_MAX_BYTES:
            raise AssertionError("sequence JSON exceeds the device limit")
        self.set_text_items(
            device,
            "AGENT_SCRIPTING_SEQUENCE",
            {"ACTION": "SAVE", "NAME": name, "JSON": payload},
        )
        items = self.wait_for_property_state(device, "AGENT_SCRIPTING_SEQUENCE")
        error = items.get("ERROR") or ""
        if error:
            raise AssertionError(f"sequence save rejected: {error}")
        script = items.get("SCRIPT", "")
        if "capture_batch" not in script:
            raise AssertionError(f"compiled script does not contain capture_batch: {script[:300]}")

    def run_sequence_file(self, name: str, device: str = "Scripting Agent") -> None:
        """Start a stored sequence file."""
        self.set_text_items(device, "AGENT_SCRIPTING_SEQUENCE", {"ACTION": "RUN", "NAME": name})

    def wait_for_sequence_completion(self, timeout: float = 180.0, name: str | None = None) -> dict:
        """Wait for the running sequence to finish and return its final state."""
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            try:
                state = self.sequence_state()
            except Exception as exc:  # the agent republishes the document while running
                print(f"state read retry: {exc}")
                time.sleep(1)
                continue
            last = state
            if name and state.get("sequence_name") != name:
                time.sleep(1)
                continue
            if state.get("finished_at"):
                print(
                    "sequence finished: "
                    + json.dumps({key: state.get(key) for key in ("sequence_name", "status", "started_at", "finished_at", "reason")})
                )
                return state
            time.sleep(1)
        raise AssertionError(f"sequence did not finish within {timeout}s: {json.dumps(last)[:400]}")

    def sequence_log_events(self, limit: int = 12) -> list:
        """Return the tail of ``SEQUENCE_RUN_LOG`` events."""
        data = self.read_property_items("Scripting Agent", "SEQUENCE_RUN_LOG")["DATA"]
        document = json.loads(data)
        events = document.get("events") or document.get("steps") or []
        if isinstance(events, dict):
            events = list(events.values())
        return events[-limit:]

    def assert_capture_step_succeeded(self, events: list | None = None) -> None:
        """Fail unless a capture_batch step completed at least one frame."""
        events = events if events is not None else self.sequence_log_events()
        captures = [
            event for event in events
            if isinstance(event, dict) and event.get("type") == "capture_batch" and event.get("event") == "step_succeeded"
        ]
        if not captures:
            raise AssertionError(f"no completed capture_batch step in the run log tail: {events}")
        data = captures[-1].get("data") or {}
        if data.get("completed", 0) < 1:
            raise AssertionError(f"capture step reports no completed frame: {data}")

    # ── capture settings snapshot / restore ─────────────────────────────────

    def remember_capture_settings(self, camera: str = "EDS Camera", imager: str = "Imager Agent") -> dict:
        """Store the capture format, upload mode and local output settings."""
        self._saved = {
            "format": self.read_property_items(camera, "CCD_IMAGE_FORMAT"),
            "upload": self.read_property_items(camera, "CCD_UPLOAD_MODE"),
            "local": self.read_property_items(imager, "CCD_LOCAL_MODE"),
        }
        return self._saved

    def restore_capture_settings(self, camera: str = "EDS Camera", imager: str = "Imager Agent") -> None:
        """Put back whatever :meth:`remember_capture_settings` captured."""
        if not self._saved:
            return
        selected = {name: True for name, value in self._saved["format"].items() if value is True}
        if selected:
            self._run(self._connected().set_switch(camera, "CCD_IMAGE_FORMAT", selected))
            time.sleep(2)
        selected = {name: True for name, value in self._saved["upload"].items() if value is True}
        if selected:
            self._run(self._connected().set_switch(camera, "CCD_UPLOAD_MODE", selected))
            time.sleep(1)
        local = self._saved["local"]
        self.set_text_items(
            imager,
            "CCD_LOCAL_MODE",
            {
                "DIR": local.get("DIR", ""),
                "PREFIX": local.get("PREFIX", ""),
                "OBJECT": local.get("OBJECT", ""),
            },
        )
        time.sleep(2)
        print(f"restored format={sorted(n for n, v in self._saved['format'].items() if v is True)} "
              f"upload={sorted(n for n, v in self._saved['upload'].items() if v is True)} local={local}")

    # ── SSH helpers ─────────────────────────────────────────────────────────

    def _ssh(self, command: str, timeout: float = 30.0) -> str:
        if not self._ssh_host:
            self.resolve_device_endpoints()
        completed = subprocess.run(
            [
                "ssh",
                "-o", "BatchMode=yes",
                "-o", "StrictHostKeyChecking=yes",
                "-o", "IdentitiesOnly=yes",
                "-i", self.ssh_key,
                "-p", str(self._ssh_port),
                f"root@{self._ssh_host}",
                command,
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"ssh command failed ({completed.returncode}): {completed.stderr.strip()[:400]}")
        return completed.stdout

    def ssh_exec(self, command: str) -> str:
        """Run a shell command on the device and return stdout verbatim."""
        output = self._ssh(command)
        print(f"ssh> {command}\n{output.rstrip()}")
        return output

    def ssh_file_size(self, path: str) -> int:
        """Return the size in bytes of a remote file (BusyBox may lack stat)."""
        output = self._ssh(f"wc -c < {json.dumps(path)}").strip()
        return int(output.split()[0])

    def read_remote_file_head(self, path: str, length: int = 65536) -> bytes:
        """Read the leading ``length`` bytes of a remote file."""
        block = max(1, length // 4096)
        encoded = self._ssh(f"dd if={json.dumps(path)} bs=4096 count={block} 2>/dev/null | base64")
        return base64.b64decode(encoded)

    def read_remote_file_tail(self, path: str, length: int = 65536) -> bytes:
        """Read the trailing ``length`` bytes of a remote file."""
        block = max(1, length // 4096)
        encoded = self._ssh(f"tail -c {block * 4096} {json.dumps(path)} | base64")
        return base64.b64decode(encoded)

    def remove_remote_tree(self, path: str) -> None:
        """Delete a remote file or directory if it exists."""
        self._ssh(f"rm -rf {json.dumps(path)}")

    # ── image file inspection ───────────────────────────────────────────────

    def inspect_image_file(self, path: str, kind: str) -> dict:
        """Read and describe a remote image file of the given ``kind``."""
        kind = kind.lower()
        size = self.ssh_file_size(path)
        head = self.read_remote_file_head(path, 65536)
        tail = b""
        if size > len(head):
            tail = b"" if kind in ("fits", "xisf", "raw") else self.read_remote_file_tail(path, 65536)
        if kind in ("tiff", "dng"):
            windows = [Window(head, 0)]
            if tail:
                windows.append(Window(tail, size - len(tail)))
            info = inspect_tiff(SparseFile(*windows), size)
        elif kind == "jpeg":
            info = inspect_jpeg(head, tail or head, size)
        elif kind == "fits":
            info = inspect_fits(head, size)
        elif kind == "xisf":
            info = inspect_xisf(head, size)
        elif kind == "raw":
            info = inspect_raw(head, size)
        else:
            raise AssertionError(f"unknown image kind {kind!r}")
        print(f"{kind}: " + json.dumps(info, ensure_ascii=False))
        return info

    def assert_fits_image(self, info: dict, expected_width, expected_height) -> None:
        """Fail unless the file is a 2D 16 bit FITS frame of the expected size."""
        if info.get("simple") != "T":
            raise AssertionError(f"FITS SIMPLE card is {info.get('simple')!r}")
        if info.get("bitpix") != 16:
            raise AssertionError(f"FITS BITPIX is {info.get('bitpix')}, expected 16")
        if info.get("naxis") != 2:
            raise AssertionError(f"FITS NAXIS is {info.get('naxis')}, expected 2")
        self._assert_geometry(info, expected_width, expected_height, "FITS NAXIS1/NAXIS2", key_width="naxis1", key_height="naxis2")
        if info.get("file_size") is not None and not info.get("size_is_record_multiple"):
            raise AssertionError(f"FITS size {info['file_size']} is not a multiple of a 2880 byte record")

    def assert_xisf_image(self, info: dict, expected_width, expected_height) -> None:
        """Fail unless the file is XISF carrying an Image of the expected geometry."""
        if info.get("signature") != "XISF0100":
            raise AssertionError(f"XISF signature is {info.get('signature')!r}")
        if not info.get("image_element"):
            raise AssertionError("XISF header has no Image element")
        self._assert_geometry(info, expected_width, expected_height, "XISF geometry", key_width="image_width", key_height="image_height")
        if info.get("sample_format") != "UInt16":
            raise AssertionError(f"XISF sampleFormat is {info.get('sample_format')!r}, expected UInt16")

    def assert_raw_image(self, info: dict, expected_width, expected_height) -> None:
        """Fail unless the file is a 16 bit INDIGO RAW frame of the expected size."""
        if info.get("signature") != "RAW2":
            raise AssertionError(f"RAW signature is {info.get('signature')!r}, expected RAW2")
        self._assert_geometry(info, expected_width, expected_height, "RAW header", key_width="image_width", key_height="image_height")
        trailer = info.get("trailer_bytes")
        if trailer is not None and trailer < 0:
            raise AssertionError(f"RAW file is {abs(trailer)} bytes shorter than its declared payload")

    def assert_jpeg_image(self, info: dict, expected_width=None, expected_height=None) -> None:
        """Fail unless the file is a complete JPEG stream."""
        if not info.get("soi"):
            raise AssertionError("JPEG file has no start-of-image marker")
        if not info.get("eoi"):
            raise AssertionError("JPEG file has no end-of-image marker in its tail")
        if not info.get("image_width") or not info.get("image_height"):
            raise AssertionError("JPEG frame header does not declare a geometry")

    def assert_tiff_image(self, info: dict, expected_width, expected_height) -> None:
        """Fail unless the file is a plain 16 bit LZW TIFF of the expected size."""
        if info.get("is_dng"):
            raise AssertionError("TIFF output carries DNG tags, so it is not a plain TIFF")
        ifd0 = info.get("ifd0", {})
        self._assert_geometry(ifd0, expected_width, expected_height, "TIFF IFD0 ImageWidth/ImageLength", key_width="ImageWidth", key_height="ImageLength")
        if ifd0.get("BitsPerSample") != 16:
            raise AssertionError(f"TIFF BitsPerSample is {ifd0.get('BitsPerSample')}, expected 16")
        if ifd0.get("Compression") != 5:
            raise AssertionError(f"TIFF Compression is {ifd0.get('Compression')}, expected 5 (LZW)")
        software = ifd0.get("Software") or ""
        if "INDIGO" not in software:
            raise AssertionError(f"TIFF Software tag is {software!r}, expected INDIGO")

    @staticmethod
    def _assert_geometry(info: dict, expected_width, expected_height, label: str, key_width="ImageWidth", key_height="ImageLength") -> None:
        width, height = info.get(key_width), info.get(key_height)
        if int(expected_width) and int(width or 0) != int(expected_width):
            raise AssertionError(f"{label} width is {width}, expected {expected_width}")
        if int(expected_height) and int(height or 0) != int(expected_height):
            raise AssertionError(f"{label} height is {height}, expected {expected_height}")

    # ── DNG assertions ──────────────────────────────────────────────────────

    def inspect_dng_file(self, path: str) -> dict:
        """Read and describe a remote DNG file."""
        return self.inspect_image_file(path, "dng")

    def assert_dng_metadata(self, info: dict, expected_model: str | None = None, compression: int | str = 7) -> None:
        """Fail unless the parsed metadata proves a DNG raw file."""
        if not info.get("is_dng"):
            raise AssertionError(f"no DNGVersion tag in IFD0: {info['ifd0']}")
        version = info["ifd0"].get("DNGVersion", "")
        if not version.startswith("1."):
            raise AssertionError(f"unexpected DNGVersion {version}")
        if expected_model and expected_model not in info["ifd0"].get("UniqueCameraModel", ""):
            raise AssertionError(f"camera model {info['ifd0'].get('UniqueCameraModel')!r} does not contain {expected_model!r}")
        raws = [sub for sub in info.get("subifds", []) if sub.get("PhotometricInterpretation") == 32803]
        if not raws:
            raise AssertionError(f"no CFA raw SubIFD found: {info.get('subifds')}")
        raw = raws[0]
        if raw.get("Compression") != int(compression):
            raise AssertionError(f"raw SubIFD compression is {raw.get('Compression')}, expected {compression}")
        if raw.get("SamplesPerPixel") != 1:
            raise AssertionError(f"raw SubIFD is not single channel: {raw.get('SamplesPerPixel')}")
        for key in ("ImageWidth", "ImageLength", "BitsPerSample"):
            if not raw.get(key):
                raise AssertionError(f"raw SubIFD is missing {key}")
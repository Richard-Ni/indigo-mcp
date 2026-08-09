"""INDIGO JSON wire protocol message serialization and deserialization.

Reference: indigo_driver_json.c (CloudMakers, INDIGO 2.0)
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


# ── Protocol constants ──────────────────────────────────────────────────────

INDIGO_VERSION_2_0 = 512  # 0x0200

# BLOB URL pattern: /blob/<ptr>.<format>
BLOB_URL_RE = re.compile(r"^/blob/(0x[0-9a-fA-F]+)\.(\w+)$")


class PropertyType(Enum):
    """INDIGO property types (matching indigo_bus.h)."""
    TEXT = "Text"
    NUMBER = "Number"
    SWITCH = "Switch"
    LIGHT = "Light"
    BLOB = "BLOB"


class PropertyState(Enum):
    IDLE = "Idle"
    OK = "Ok"
    BUSY = "Busy"
    ALERT = "Alert"


class PropertyPerm(Enum):
    RO = "ro"
    RW = "rw"
    WO = "wo"


class SwitchRule(Enum):
    ONE_OF_MANY = "OneOfMany"
    AT_MOST_ONE = "AtMostOne"
    ANY_OF_MANY = "AnyOfMany"


# ── Message types (server → client) ─────────────────────────────────────────

OUTBOUND_TYPES = {
    "defTextVector": PropertyType.TEXT,
    "defNumberVector": PropertyType.NUMBER,
    "defSwitchVector": PropertyType.SWITCH,
    "defLightVector": PropertyType.LIGHT,
    "defBLOBVector": PropertyType.BLOB,
    "setTextVector": PropertyType.TEXT,
    "setNumberVector": PropertyType.NUMBER,
    "setSwitchVector": PropertyType.SWITCH,
    "setLightVector": PropertyType.LIGHT,
    "setBLOBVector": PropertyType.BLOB,
    "deleteProperty": None,
    "message": None,
}

# ── Message types (client → server) ─────────────────────────────────────────

INBOUND_TYPES = {
    "newTextVector",
    "newNumberVector",
    "newSwitchVector",
    "newBLOBVector",
    "getProperties",
}


@dataclass
class Item:
    """Single property item (text/number/switch/light/BLOB)."""
    name: str = ""
    label: str = ""
    value: Any = None
    # Number-specific
    min: float | None = None
    max: float | None = None
    step: float | None = None
    target: float | None = None
    fmt: str = "%.3f"
    # BLOB-specific
    blob_format: str = ""
    blob_url: str = ""
    blob_size: int = 0

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Item:
        return cls(
            name=data.get("name", ""),
            label=data.get("label", ""),
            value=data.get("value"),
            min=data.get("min"),
            max=data.get("max"),
            step=data.get("step"),
            target=data.get("target"),
            fmt=data.get("format", "%.3f"),
        )


@dataclass
class Property:
    """An INDIGO property (collection of items)."""
    device: str = ""
    name: str = ""
    group: str = ""
    label: str = ""
    type: PropertyType = PropertyType.TEXT
    state: PropertyState = PropertyState.OK
    perm: PropertyPerm = PropertyPerm.RO
    rule: SwitchRule | None = None
    version: int = 0
    items: list[Item] = field(default_factory=list)
    message: str = ""
    is_definition: bool = False

    def get_item(self, name: str) -> Item | None:
        for item in self.items:
            if item.name == name:
                return item
        return None


# ── Message parsing ─────────────────────────────────────────────────────────

def parse_message(line: str) -> str | Property | list[Property] | None:
    """Parse one JSON line from the INDIGO server.

    Returns:
        str for "message" type, Property for a single property,
        list for getProperties response, or None for unrecognised.
    """
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return None

    for msg_type, prop_type in OUTBOUND_TYPES.items():
        if msg_type in data:
            payload = data[msg_type]
            if msg_type == "message":
                return str(payload)
            if msg_type == "deleteProperty":
                return Property(
                    device=payload.get("device", ""),
                    name=payload.get("name", ""),
                    message=payload.get("message", ""),
                )
            return _build_property(payload, prop_type, msg_type.startswith("def"))

    return None


def _build_property(
    payload: dict[str, Any], prop_type: PropertyType, is_def: bool
) -> Property:
    items = [Item.from_json(i) for i in payload.get("items", [])]
    prop = Property(
        device=payload.get("device", ""),
        name=payload.get("name", ""),
        group=payload.get("group", "") if is_def else "",
        label=payload.get("label", "") if is_def else "",
        type=prop_type,
        state=PropertyState(payload.get("state", "Ok")),
        perm=PropertyPerm(payload.get("perm", "ro")) if is_def else PropertyPerm.RO,
        rule=SwitchRule(payload.get("rule")) if is_def and prop_type == PropertyType.SWITCH else None,
        version=payload.get("version", 0) if is_def else 0,
        items=items,
        message=payload.get("message", ""),
        is_definition=is_def,
    )
    return prop


# ── Message building (client → server) ──────────────────────────────────────

def build_get_properties(
    version: int = INDIGO_VERSION_2_0,
    device: str = "",
    prop_name: str = "",
) -> str:
    """Build a getProperties request."""
    payload: dict[str, Any] = {"version": version}
    if device:
        payload["device"] = device
    if prop_name:
        payload["name"] = prop_name
    return json.dumps({"getProperties": payload}) + "\n"


def build_new_switch(
    device: str, prop_name: str, items: dict[str, bool]
) -> str:
    """Build a newSwitchVector change request."""
    return json.dumps({
        "newSwitchVector": {
            "device": device,
            "name": prop_name,
            "items": [
                {"name": name, "value": value}
                for name, value in items.items()
            ],
        }
    }) + "\n"


def build_new_number(
    device: str, prop_name: str, items: dict[str, float], targets: dict[str, float] | None = None
) -> str:
    """Build a newNumberVector change request."""
    item_list = []
    for name, value in items.items():
        entry: dict[str, Any] = {"name": name, "value": value}
        if targets and name in targets:
            entry["target"] = targets[name]
        item_list.append(entry)
    return json.dumps({
        "newNumberVector": {
            "device": device,
            "name": prop_name,
            "items": item_list,
        }
    }) + "\n"


def build_new_text(
    device: str, prop_name: str, items: dict[str, str]
) -> str:
    """Build a newTextVector change request."""
    return json.dumps({
        "newTextVector": {
            "device": device,
            "name": prop_name,
            "items": [
                {"name": name, "value": value}
                for name, value in items.items()
            ],
        }
    }) + "\n"


def build_new_blob(
    device: str, prop_name: str, items: dict[str, str]
) -> str:
    """Build a newBLOBVector upload request."""
    return json.dumps({
        "newBLOBVector": {
            "device": device,
            "name": prop_name,
            "items": [
                {"name": name, "value": value}
                for name, value in items.items()
            ],
        }
    }) + "\n"


# ── Device interface parser ─────────────────────────────────────────────────

DEVICE_INTERFACES = {
    1 << 0: "Mount",
    1 << 1: "CCD",
    1 << 2: "Guider",
    1 << 3: "Focuser",
    1 << 4: "Wheel",
    1 << 5: "Dome",
    1 << 6: "GPS",
    1 << 8: "AO",
    1 << 12: "Rotator",
    1 << 14: "Agent",
    1 << 15: "AUX",
}


def parse_device_interface(value: int) -> list[str]:
    """Parse device interface bitfield to human-readable list."""
    interfaces = []
    if value & (1 << 15):
        # AUX subtypes
        subtypes = {
            1 << 16: "Joystick",
            1 << 17: "Shutter",
            1 << 18: "Powerbox",
            1 << 19: "SQM",
            1 << 20: "DustCap",
            1 << 21: "LightBox",
            1 << 22: "Weather",
            1 << 23: "GPIO",
        }
        matched = False
        for bit, name in subtypes.items():
            if value & bit:
                interfaces.append(f"AUX.{name}")
                matched = True
        if not matched:
            interfaces.append("AUX")
    else:
        for bit, name in DEVICE_INTERFACES.items():
            if value & bit and bit != (1 << 15):
                interfaces.append(name)
    return interfaces

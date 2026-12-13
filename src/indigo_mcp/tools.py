"""MCP tool implementations for INDIGO device control."""

from __future__ import annotations

import asyncio
import base64
from typing import Any
from weakref import WeakValueDictionary

from mcp.types import Tool, TextContent, ImageContent

from .capture_preview import capture_preview
from .client import IndigoClient
from .mount_status import inspect_mount_status
from .plate_solve import plate_solve
from .polar_survey import survey as polar_survey
from .visibility import sky_visibility
from .protocol import Property, PropertyState, parse_device_interface


def _fmt_property(prop: Property) -> dict[str, Any]:
    """Format a Property into a JSON-serializable dict."""
    result: dict[str, Any] = {
        "device": prop.device,
        "name": prop.name,
        "type": prop.type.value,
        "state": prop.state.value,
    }
    if prop.group:
        result["group"] = prop.group
    if prop.label:
        result["label"] = prop.label
    if prop.message:
        result["message"] = prop.message

    items = []
    for item in prop.items:
        entry: dict[str, Any] = {"name": item.name}
        if item.value is not None:
            entry["value"] = item.value
        if item.target is not None:
            entry["target"] = item.target
        if item.min is not None:
            entry["min"] = item.min
            entry["max"] = item.max
            entry["step"] = item.step
        if item.label:
            entry["label"] = item.label
        items.append(entry)
    if items:
        result["items"] = items

    return result


# ── Tool registry ───────────────────────────────────────────────────────────

TOOLS = [
    Tool(
        name="indigo_polar_axis_test",
        description="Preview a three-ring polar alignment survey. execute=true slews an already unparked mount to 24 positions, solves 1s images, fits the polar axis, then parks. Use an exclusive observing window.",
        inputSchema={"type":"object", "additionalProperties":False,"properties":{
            "execute":{"type":"boolean","default":False},
            "pressure_hpa":{"type":"number","minimum":100,"maximum":1100,"description":"Actual station pressure, not sea-level pressure. Required for execution."},
            "temp_c":{"type":"number","minimum":-80,"maximum":60,"description":"Ambient temperature, required for execution."},
        }},
    ),
    Tool(
        name="indigo_sky_visibility",
        description="Read the selected mount's site and report the geometric visible hemisphere. Optionally test a J2000 RA/Dec pair. No hardware changes.",
        inputSchema={"type": "object", "additionalProperties": False, "properties": {
            "agent_device": {"type": "string", "default": "Mount Agent"},
            "ra_hours": {"type": "number", "minimum": 0, "exclusiveMaximum": 24},
            "dec_deg": {"type": "number", "minimum": -90, "maximum": 90},
            "at": {"type": "string", "format": "date-time", "description": "ISO timestamp with timezone; defaults to current UTC."},
        }},
    ),
    Tool(
        name="indigo_plate_solve",
        description="Capture once with the related Imager Agent using the configured solver exposure. Return fresh WCS without syncing or moving the mount.",
        inputSchema={"type": "object", "additionalProperties": False, "properties": {
            "device": {"type": "string", "default": "Plate Solve Agent"},
            "timeout": {"type": "number", "exclusiveMinimum": 0, "maximum": 900, "default": 180,
                        "description": "Seconds to wait after preflight; no retry or abort on timeout."},
        }},
    ),
    Tool(
        name="indigo_list_devices",
        description="List all connected INDIGO devices with their interface types and connection status.",
        inputSchema={
            "type": "object",
            "properties": {},
        },
    ),
    Tool(
        name="indigo_get_property",
        description="Get the current value of a specific property on an INDIGO device.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device name (e.g., 'CCD Simulator')",
                },
                "name": {
                    "type": "string",
                    "description": "Property name (e.g., 'CCD_EXPOSURE')",
                },
            },
            "required": ["device", "name"],
        },
    ),
    Tool(
        name="indigo_mount_status_report",
        description="Read mount connection, coordinates, park, tracking and agent activity. Reports missing or abnormal telemetry; does not certify mechanical safety or authorize motion.",
        inputSchema={"type": "object", "properties": {"agent_device": {"type": "string", "default": "Mount Agent"}}},
    ),
    Tool(
        name="indigo_set_switch",
        description="Toggle a switch property on an INDIGO device. Used for ON/OFF controls, connection, mode selection.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device name",
                },
                "name": {
                    "type": "string",
                    "description": "Switch property name (e.g., 'CONNECTION')",
                },
                "items": {
                    "type": "object",
                    "description": "Switch item names mapped to boolean values",
                },
            },
            "required": ["device", "name", "items"],
        },
    ),
    Tool(
        name="indigo_set_number",
        description="Set numeric property values on an INDIGO device. Used for exposure time, coordinates, positions.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device name",
                },
                "name": {
                    "type": "string",
                    "description": "Number property name (e.g., 'CCD_EXPOSURE')",
                },
                "items": {
                    "type": "object",
                    "description": "Item names mapped to numeric values",
                },
                "targets": {
                    "type": "object",
                    "description": "Optional: item names mapped to target values",
                },
            },
            "required": ["device", "name", "items"],
        },
    ),
    Tool(
        name="indigo_set_text",
        description="Set text property values on an INDIGO device. Used for file paths, names, configuration strings.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Device name",
                },
                "name": {
                    "type": "string",
                    "description": "Text property name",
                },
                "items": {
                    "type": "object",
                    "description": "Item names mapped to string values",
                },
            },
            "required": ["device", "name", "items"],
        },
    ),
    Tool(
        name="indigo_capture_image",
        description="Take an exposure with a CCD camera. Sets exposure time and returns the image URL when complete.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "CCD device name (e.g., 'CCD Simulator')",
                },
                "exposure": {
                    "type": "number",
                    "description": "Exposure time in seconds",
                },
            },
            "required": ["device", "exposure"],
        },
    ),
    Tool(
        name="indigo_capture_preview",
        description="Capture one CCD exposure and return its JPEG preview as image content.",
        inputSchema={"type": "object", "properties": {"device": {"type": "string"}, "exposure": {"type": "number", "exclusiveMinimum": 0, "maximum": 600}}, "required": ["device", "exposure"]},
    ),
    Tool(
        name="indigo_abort_exposure",
        description="Abort an ongoing CCD exposure.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "CCD device name",
                },
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_slew",
        description="Slew telescope mount to equatorial coordinates (RA, Dec).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Mount device name (e.g., 'Mount Simulator')",
                },
                "ra": {
                    "type": "number",
                    "description": "Right Ascension in hours (0-24)",
                },
                "dec": {
                    "type": "number",
                    "description": "Declination in degrees (-90 to +90)",
                },
            },
            "required": ["device", "ra", "dec"],
        },
    ),
    Tool(
        name="indigo_park",
        description="Park the telescope mount to its home position.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Mount device name",
                },
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_stop_mount",
        description="Stop all mount movement immediately.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Mount device name",
                },
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_move_focuser",
        description="Move the focuser by a relative number of steps.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Focuser device name",
                },
                "steps": {
                    "type": "integer",
                    "description": "Relative steps to move (positive = out, negative = in)",
                },
            },
            "required": ["device", "steps"],
        },
    ),
    Tool(
        name="indigo_set_tracking",
        description="Enable or disable mount tracking.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {
                    "type": "string",
                    "description": "Mount device name",
                },
                "enabled": {
                    "type": "boolean",
                    "description": "True to enable tracking, False to disable",
                },
            },
            "required": ["device", "enabled"],
        },
    ),
    # ── EDS Camera ──────────────────────────────────────────────────────
    Tool(
        name="indigo_eds_cooler",
        description="Set EDS camera cooler target temperature and read current power/temperature.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
                "temperature": {"type": "number", "description": "Target temperature in Celsius (negative = cooling)"},
            },
            "required": ["device", "temperature"],
        },
    ),
    Tool(
        name="indigo_eds_cooler_power",
        description="Read EDS camera cooler power consumption percentage.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_eds_panel_preview",
        description="Enable/disable EDS panel preview mode (HFD/FWHM measurement).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
                "enabled": {"type": "boolean", "description": "True = panel view, False = frame view"},
            },
            "required": ["device", "enabled"],
        },
    ),
    Tool(
        name="indigo_eds_panel_hfd",
        description="Read EDS panel HFD (Half-Flux Diameter), FWHM, peak, and best panel index.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_eds_guide_panel",
        description="Configure EDS guide panel dimensions (width/height).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Guide CCD device name"},
                "width": {"type": "integer", "description": "Panel width in pixels"},
                "height": {"type": "integer", "description": "Panel height in pixels"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_eds_dark_enable",
        description="Enable/disable EDS dark frame subtraction.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
                "enabled": {"type": "boolean", "description": "Enable dark subtraction"},
            },
            "required": ["device", "enabled"],
        },
    ),
    Tool(
        name="indigo_eds_dark_status",
        description="Read EDS dark frame status (enabled/disabled, detail).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_eds_dark_metadata",
        description="Read EDS dark frame metadata (source, exposure, ISO, temperature, captured time).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "CCD device name"},
            },
            "required": ["device"],
        },
    ),
    # ── EDS Focuser ─────────────────────────────────────────────────────
    Tool(
        name="indigo_eds_focuser_aperture",
        description="Set EDS focuser lens aperture (mm).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Focuser device name"},
                "aperture": {"type": "number", "description": "Aperture in mm"},
            },
            "required": ["device", "aperture"],
        },
    ),
    Tool(
        name="indigo_eds_focuser_focal_length",
        description="Set EDS focuser lens focal length (mm).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Focuser device name"},
                "focal_length": {"type": "number", "description": "Focal length in mm"},
            },
            "required": ["device", "focal_length"],
        },
    ),
    Tool(
        name="indigo_eds_focuser_feedback",
        description="Enable/disable EDS focuser position feedback.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Focuser device name"},
                "enabled": {"type": "boolean", "description": "Enable position feedback"},
            },
            "required": ["device", "enabled"],
        },
    ),
    Tool(
        name="indigo_eds_focuser_ccd_lens",
        description="Push CCD lens parameters (aperture, focal_length) to EDS focuser.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Focuser device name"},
                "aperture": {"type": "number", "description": "Aperture in mm"},
                "focal_length": {"type": "number", "description": "Focal length in mm"},
            },
            "required": ["device", "aperture", "focal_length"],
        },
    ),
    # ── LX200 Mount ─────────────────────────────────────────────────────
    Tool(
        name="indigo_lx200_mount_type",
        description="Select LX200 mount type (Meade, EQMac, 10Micron, Gemini, StarGo, AP, OnStep, Pulsar, ZWO_AM, NYX, OAT, TeenAstro, Generic).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
                "mount_type": {
                    "type": "string",
                    "enum": ["DETECT", "MEADE", "EQMAC", "10MIC", "GEMINI", "STARGO", "STARGO2", "AP", "ONSTEP", "PULSAR", "ZWO_AM", "NYX", "OAT", "TEEN_ASTRO", "AGOTINO", "GENERIC"],
                    "description": "Mount type to select",
                },
            },
            "required": ["device", "mount_type"],
        },
    ),
    Tool(
        name="indigo_lx200_mount_mode",
        description="Read LX200 mount mode (EQUATORIAL or ALTAZ).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_lx200_force_flip",
        description="Enable/disable forced meridian flip on LX200 mount.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
                "enabled": {"type": "boolean", "description": "Enable forced meridian flip"},
            },
            "required": ["device", "enabled"],
        },
    ),
    Tool(
        name="indigo_lx200_utc_source",
        description="Select UTC time source (HOST or CLIENT).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
                "source": {"type": "string", "enum": ["HOST", "CLIENT"], "description": "UTC time source"},
            },
            "required": ["device", "source"],
        },
    ),
    Tool(
        name="indigo_lx200_sync_time",
        description="Sync system time from host to mount.",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
            },
            "required": ["device"],
        },
    ),
    Tool(
        name="indigo_lx200_device_info",
        description="Read LX200 mount device info (serial number, device ID, software version).",
        inputSchema={
            "type": "object",
            "properties": {
                "device": {"type": "string", "description": "Mount device name"},
            },
            "required": ["device"],
        },
    ),
    # ── Imager Agent ────────────────────────────────────────────────────
    Tool(
        name="indigo_imager_start_batch",
        description="Start a batch capture sequence. Sets count, exposure time, and delay between frames.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
                "count": {"type": "integer", "description": "Number of frames"},
                "exposure": {"type": "number", "description": "Exposure time in seconds"},
                "delay": {"type": "number", "description": "Delay between frames in seconds (default: 0)"},
                "dither_frames": {"type": "integer", "description": "Frames to skip before dither (default: 0)"},
            },
            "required": ["agent_device", "count", "exposure"],
        },
    ),
    Tool(
        name="indigo_imager_start_focus",
        description="Start auto-focus routine using HFD/FWHM estimator with U-curve or iterative method.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
                "exposure": {"type": "number", "description": "Exposure time for focus frames (s)"},
                "samples": {"type": "integer", "description": "Number of U-curve samples (default: 9)"},
                "step": {"type": "integer", "description": "Focuser step between samples"},
                "backlash": {"type": "integer", "description": "Backlash compensation steps (default: 0)"},
            },
            "required": ["agent_device", "exposure"],
        },
    ),
    Tool(
        name="indigo_imager_start_sequence",
        description="Start a pre-configured imaging sequence.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_imager_abort",
        description="Abort current imager agent process (batch, focus, sequence, etc.).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_imager_pause",
        description="Pause/resume imager agent process.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
                "pause": {"type": "boolean", "description": "True to pause, False to resume"},
            },
            "required": ["agent_device", "pause"],
        },
    ),
    Tool(
        name="indigo_imager_download_file",
        description="Download a captured image file from the remote device.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
                "filename": {"type": "string", "description": "Filename to download"},
            },
            "required": ["agent_device", "filename"],
        },
    ),
    Tool(
        name="indigo_imager_list_files",
        description="List captured image files available for download.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Imager Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    # ── Guider Agent ────────────────────────────────────────────────────
    Tool(
        name="indigo_guider_start_calibration",
        description="Start guider calibration process.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
                "exposure": {"type": "number", "description": "Guide exposure time in seconds (default: 1.0)"},
                "cal_steps": {"type": "integer", "description": "Max calibration steps (default: 15)"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_guider_start_guiding",
        description="Start guiding (with or without calibration first).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
                "calibrate_first": {"type": "boolean", "description": "Run calibration before guiding (default: false)"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_guider_abort",
        description="Abort current guider process (calibration or guiding).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_guider_get_stats",
        description="Read guider statistics: RMSE (RA/Dec), drift, SNR, dithering state.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_guider_set_dec_mode",
        description="Set guider DEC correction direction (Both, North, South, None).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
                "mode": {"type": "string", "enum": ["BOTH", "NORTH", "SOUTH", "NONE"], "description": "DEC correction direction"},
            },
            "required": ["agent_device", "mode"],
        },
    ),
    Tool(
        name="indigo_guider_set_detection_mode",
        description="Set star detection mode (Selection, Weighted Selection, Donuts, Centroid).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
                "mode": {"type": "string", "enum": ["SELECTION", "WEIGHTED_SELECTION", "DONUTS", "CENTROID"], "description": "Detection mode"},
            },
            "required": ["agent_device", "mode"],
        },
    ),
    Tool(
        name="indigo_guider_dither",
        description="Trigger or reset dithering.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Guider Agent device name"},
                "action": {"type": "string", "enum": ["TRIGGER", "RESET"], "description": "TRIGGER to dither, RESET to clear"},
            },
            "required": ["agent_device", "action"],
        },
    ),
    # ── Mount Agent ─────────────────────────────────────────────────────
    Tool(
        name="indigo_mount_agent_slew",
        description="Slew mount via Mount Agent to RA/Dec coordinates with tracking option.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
                "ra": {"type": "number", "description": "Right Ascension in hours"},
                "dec": {"type": "number", "description": "Declination in degrees"},
                "track": {"type": "boolean", "description": "Start tracking after slew (default: true)"},
            },
            "required": ["agent_device", "ra", "dec"],
        },
    ),
    Tool(
        name="indigo_mount_agent_sync",
        description="Sync mount coordinates via Mount Agent.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
                "ra": {"type": "number", "description": "Right Ascension in hours"},
                "dec": {"type": "number", "description": "Declination in degrees"},
            },
            "required": ["agent_device", "ra", "dec"],
        },
    ),
    Tool(
        name="indigo_mount_agent_park",
        description="Park mount via Mount Agent.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_mount_agent_unpark",
        description="Unpark mount via Mount Agent.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_mount_agent_slew_rate",
        description="Set mount slew rate (GUIDE, CENTERING, FIND, MAX).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
                "rate": {"type": "string", "enum": ["GUIDE", "CENTERING", "FIND", "MAX"], "description": "Slew rate"},
            },
            "required": ["agent_device", "rate"],
        },
    ),
    Tool(
        name="indigo_mount_agent_move",
        description="Move mount in a direction (north/south/east/west) for manual adjustment.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
                "direction": {"type": "string", "enum": ["NORTH", "SOUTH", "EAST", "WEST"], "description": "Move direction"},
                "duration_ms": {"type": "integer", "description": "Move duration in milliseconds (0 = continuous, must call stop)"},
            },
            "required": ["agent_device", "direction"],
        },
    ),
    Tool(
        name="indigo_mount_agent_stop",
        description="Stop all mount movement immediately via Mount Agent.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Mount Agent device name"},
            },
            "required": ["agent_device"],
        },
    ),
    # ── Scripting Agent ─────────────────────────────────────────────────
    Tool(
        name="indigo_script_upload",
        description="Upload a JavaScript script to the INDIGO Scripting Agent and persist it. The script is stored under the given name, can be executed later with indigo_script_execute, and survives server restart.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name (default: 'Scripting Agent')"},
                "name": {"type": "string", "description": "Script name (shown in EXECUTE_SCRIPT switch labels)"},
                "script": {"type": "string", "description": "JavaScript source code of the script"},
            },
            "required": ["agent_device", "name", "script"],
        },
    ),
    Tool(
        name="indigo_script_list",
        description="List all scripts stored on the INDIGO Scripting Agent: names, slot property names, and content length (or full content with include_content).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name"},
                "include_content": {"type": "boolean", "description": "Include full script source in the response (default: false)", "default": False},
            },
            "required": ["agent_device"],
        },
    ),
    Tool(
        name="indigo_script_execute",
        description="Execute a previously uploaded script by name on the INDIGO Scripting Agent and wait for its completion state (Busy -> Ok/Alert). For long-running sequences use indigo_script_monitor afterwards to track progress.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name"},
                "name": {"type": "string", "description": "Name of the stored script to execute"},
                "timeout": {"type": "number", "description": "Seconds to wait for completion state (default: 10)", "default": 10},
            },
            "required": ["agent_device", "name"],
        },
    ),
    Tool(
        name="indigo_script_run",
        description="Run an inline JavaScript snippet on the INDIGO Scripting Agent without storing it. Use for one-off commands or to launch a Sequencer.js sequence directly. State returns Busy -> Ok/Alert; long-running sequences keep running after Ok (track with indigo_script_monitor).",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name"},
                "script": {"type": "string", "description": "JavaScript source code to execute"},
                "timeout": {"type": "number", "description": "Seconds to wait for completion state (default: 10)", "default": 10},
            },
            "required": ["agent_device", "script"],
        },
    ),
    Tool(
        name="indigo_script_delete",
        description="Delete a stored script from the INDIGO Scripting Agent by name.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name"},
                "name": {"type": "string", "description": "Name of the stored script to delete"},
            },
            "required": ["agent_device", "name"],
        },
    ),
    Tool(
        name="indigo_script_monitor",
        description="Monitor script execution on the Scripting Agent for a duration: collects EXECUTE_SCRIPT state changes, all server message lines (script logs via indigo_send_message), and optionally additional watched property updates. Returns the state/message trace as JSON.",
        inputSchema={
            "type": "object",
            "properties": {
                "agent_device": {"type": "string", "description": "Scripting Agent device name"},
                "name": {"type": "string", "description": "Script name to monitor (informational; state updates are per-EXECUTE_SCRIPT property). Empty = monitor all"},
                "timeout": {"type": "number", "description": "Total monitoring duration in seconds (default: 30)", "default": 30},
                "watch": {"type": "string", "description": "Comma-separated property names to collect updates for (e.g. 'CCD_EXPOSURE,CCD_TEMPERATURE')", "default": ""},
            },
            "required": ["agent_device"],
        },
    ),
]
# ── Tool handlers ───────────────────────────────────────────────────────────


_capture_locks: WeakValueDictionary[tuple[str, int, str], asyncio.Lock] = WeakValueDictionary()


async def handle_tool(
    client: IndigoClient, tool_name: str, arguments: dict[str, Any]
) -> list[TextContent | ImageContent]:
    """Dispatch tool call to the appropriate handler."""

    if tool_name in ("indigo_capture_preview", "indigo_capture_image"):
        try:
            device = arguments["device"]
            key = (client.host, client.port, device)
            lock = _capture_locks.get(key)
            if lock is None:
                lock = _capture_locks[key] = asyncio.Lock()
            async with lock:
                if tool_name == "indigo_capture_image":
                    return [TextContent(type="text", text=await _handle_capture_image(client, arguments))]
                data = await capture_preview(client, device, float(arguments["exposure"]))
                return [ImageContent(type="image", data=base64.b64encode(data).decode("ascii"), mimeType="image/jpeg")]
        except Exception as exc:
            return [TextContent(type="text", text=f"Error: {exc}")]

    handlers = {
        "indigo_plate_solve": plate_solve,
        "indigo_polar_axis_test": polar_survey,
        "indigo_sky_visibility": sky_visibility,
        "indigo_list_devices": _handle_list_devices,
        "indigo_get_property": _handle_get_property,
        "indigo_mount_status_report": _handle_mount_status_report,
        "indigo_set_switch": _handle_set_switch,
        "indigo_set_number": _handle_set_number,
        "indigo_set_text": _handle_set_text,

        "indigo_abort_exposure": _handle_abort_exposure,
        "indigo_slew": _handle_slew,
        "indigo_park": _handle_park,
        "indigo_stop_mount": _handle_stop_mount,
        "indigo_move_focuser": _handle_move_focuser,
        "indigo_set_tracking": _handle_set_tracking,
        # ── EDS Camera ──
        "indigo_eds_cooler": _handle_eds_cooler,
        "indigo_eds_cooler_power": _handle_eds_cooler_power,
        "indigo_eds_panel_preview": _handle_eds_panel_preview,
        "indigo_eds_panel_hfd": _handle_eds_panel_hfd,
        "indigo_eds_guide_panel": _handle_eds_guide_panel,
        "indigo_eds_dark_enable": _handle_eds_dark_enable,
        "indigo_eds_dark_status": _handle_eds_dark_status,
        "indigo_eds_dark_metadata": _handle_eds_dark_metadata,
        # ── EDS Focuser ──
        "indigo_eds_focuser_aperture": _handle_eds_focuser_aperture,
        "indigo_eds_focuser_focal_length": _handle_eds_focuser_focal_length,
        "indigo_eds_focuser_feedback": _handle_eds_focuser_feedback,
        "indigo_eds_focuser_ccd_lens": _handle_eds_focuser_ccd_lens,
        # ── LX200 Mount ──
        "indigo_lx200_mount_type": _handle_lx200_mount_type,
        "indigo_lx200_mount_mode": _handle_lx200_mount_mode,
        "indigo_lx200_force_flip": _handle_lx200_force_flip,
        "indigo_lx200_utc_source": _handle_lx200_utc_source,
        "indigo_lx200_sync_time": _handle_lx200_sync_time,
        "indigo_lx200_device_info": _handle_lx200_device_info,
        # ── Imager Agent ──
        "indigo_imager_start_batch": _handle_imager_start_batch,
        "indigo_imager_start_focus": _handle_imager_start_focus,
        "indigo_imager_start_sequence": _handle_imager_start_sequence,
        "indigo_imager_abort": _handle_imager_abort,
        "indigo_imager_pause": _handle_imager_pause,
        "indigo_imager_download_file": _handle_imager_download_file,
        "indigo_imager_list_files": _handle_imager_list_files,
        # ── Guider Agent ──
        "indigo_guider_start_calibration": _handle_guider_start_calibration,
        "indigo_guider_start_guiding": _handle_guider_start_guiding,
        "indigo_guider_abort": _handle_guider_abort,
        "indigo_guider_get_stats": _handle_guider_get_stats,
        "indigo_guider_set_dec_mode": _handle_guider_set_dec_mode,
        "indigo_guider_set_detection_mode": _handle_guider_set_detection_mode,
        "indigo_guider_dither": _handle_guider_dither,
        # ── Mount Agent ──
        "indigo_mount_agent_slew": _handle_mount_agent_slew,
        "indigo_mount_agent_sync": _handle_mount_agent_sync,
        "indigo_mount_agent_park": _handle_mount_agent_park,
        "indigo_mount_agent_unpark": _handle_mount_agent_unpark,
        "indigo_mount_agent_slew_rate": _handle_mount_agent_slew_rate,
        "indigo_mount_agent_move": _handle_mount_agent_move,
        "indigo_mount_agent_stop": _handle_mount_agent_stop,
        # ── Scripting Agent ──
        "indigo_script_upload": _handle_script_upload,
        "indigo_script_list": _handle_script_list,
        "indigo_script_execute": _handle_script_execute,
        "indigo_script_run": _handle_script_run,
        "indigo_script_delete": _handle_script_delete,
        "indigo_script_monitor": _handle_script_monitor,
    }

    handler = handlers.get(tool_name)
    if not handler:
        return [TextContent(type="text", text=f"Unknown tool: {tool_name}")]

    try:
        result = await handler(client, arguments)
        return [TextContent(type="text", text=result)]
    except Exception as e:
        return [TextContent(type="text", text=f"Error: {e}")]


async def _handle_list_devices(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    props = await client.request_and_collect(collect_timeout=3.0)
    devices: dict[str, dict[str, Any]] = {}

    for prop in props:
        if not prop.device:
            continue
        dev = devices.setdefault(prop.device, {"properties": {}, "info": {}})

        if prop.name == "INFO":
            for item in prop.items:
                if item.name == "DEVICE_INTERFACE" and item.value:
                    try:
                        iface = int(item.value)
                    except (ValueError, TypeError):
                        iface = 0
                    dev["interfaces"] = parse_device_interface(iface)
                elif item.name in ("DEVICE_NAME", "DEVICE_MODEL", "DEVICE_VERSION"):
                    dev["info"][item.name] = item.value
        elif prop.name == "CONNECTION":
            for item in prop.items:
                if item.name == "CONNECTED":
                    dev["connected"] = item.value

        dev["properties"][prop.name] = {
            "type": prop.type.value,
            "state": prop.state.value,
            "label": prop.label,
        }

    import json
    return json.dumps(devices, indent=2, default=str)


async def _handle_get_property(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    device = args["device"]
    name = args["name"]
    props = await client.request_and_collect(device=device, prop_name=name, collect_timeout=3.0)

    import json
    result = [_fmt_property(p) for p in props if p.name == name]
    if not result:
        return f"Property '{name}' not found on device '{device}'"
    return json.dumps(result, indent=2)


async def _handle_mount_status_report(client: IndigoClient, args: dict[str, Any]) -> str:
    import json
    return json.dumps(await inspect_mount_status(client, args.get("agent_device", "Mount Agent")), indent=2)


async def _handle_set_switch(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_switch(args["device"], args["name"], args["items"])
    # Wait for state change response
    props = await _wait_for_property(
        client, args["device"], args["name"], timeout=5.0
    )
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_set_number(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_number(
        args["device"], args["name"], args["items"], args.get("targets")
    )
    props = await _wait_for_property(
        client, args["device"], args["name"], timeout=5.0
    )
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_set_text(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_text(args["device"], args["name"], args["items"])
    props = await _wait_for_property(
        client, args["device"], args["name"], timeout=5.0
    )
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_capture_image(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    device = args["device"]
    exposure = float(args["exposure"])

    # Set exposure time
    await client.set_number(device, "CCD_EXPOSURE", {"EXPOSURE": exposure})

    # Wait for exposure to complete, collecting BLOB URL
    collected: list[Property] = []
    async for msg in client.listen(timeout=exposure + 10.0):
        if isinstance(msg, Property) and msg.device == device:
            collected.append(msg)
            if msg.name == "CCD_IMAGE" and msg.state == PropertyState.OK:
                break
            if msg.name == "CCD_EXPOSURE" and msg.state == PropertyState.ALERT:
                break  # Error

    import json
    return json.dumps([_fmt_property(p) for p in collected], indent=2)


async def _handle_abort_exposure(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_switch(
        args["device"], "CCD_ABORT_EXPOSURE", {"ABORT_EXPOSURE": True}
    )
    return "Abort sent"


async def _handle_slew(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_number(
        args["device"],
        "MOUNT_EQUATORIAL_COORDINATES",
        {"RA": float(args["ra"]), "DEC": float(args["dec"])},
    )
    return f"Slewing to RA={args['ra']}h, DEC={args['dec']}°"


async def _handle_park(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_switch(args["device"], "MOUNT_PARK", {"PARK": True})
    return "Parking mount"


async def _handle_stop_mount(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    await client.set_switch(args["device"], "MOUNT_ABORT_MOTION", {"ABORT_MOTION": True})
    return "Mount stopped"


async def _handle_move_focuser(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    steps = int(args["steps"])
    await client.set_number(
        args["device"],
        "FOCUSER_STEPS",
        {"STEPS": float(steps)},
    )
    return f"Moved focuser by {steps} steps"


async def _handle_set_tracking(
    client: IndigoClient, args: dict[str, Any]
) -> str:
    enabled = bool(args["enabled"])
    items = {"ON": enabled}
    if not enabled:
        items["OFF"] = True
    await client.set_switch(args["device"], "MOUNT_TRACKING", items)
    return f"Tracking {'enabled' if enabled else 'disabled'}"


# ═══════════════════════════════════════════════════════════════════════
# EDS Camera handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_eds_cooler(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    temp = float(args["temperature"])
    # Set target temperature
    await client.set_number(device, "CCD_TEMPERATURE", {"TEMPERATURE": temp})
    # Enable cooler if not already on
    await client.set_switch(device, "CCD_COOLER", {"ON": True})
    # Wait for temperature readback
    props = await _wait_for_property(client, device, "CCD_TEMPERATURE", timeout=5.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_eds_cooler_power(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="CCD_COOLER_POWER", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_eds_panel_preview(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    enabled = bool(args["enabled"])
    await client.set_switch(
        device, "CCD_PANEL_PREVIEW",
        {"ON": enabled, "OFF": not enabled},
    )
    return f"Panel preview {'enabled' if enabled else 'disabled'}"


async def _handle_eds_panel_hfd(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="EDS_PANEL_HFD", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_eds_guide_panel(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    items = {}
    if "width" in args:
        items["WIDTH"] = float(args["width"])
    if "height" in args:
        items["HEIGHT"] = float(args["height"])
    if items:
        await client.set_number(device, "EDS_GUIDE_PANEL", items)
    props = await _wait_for_property(client, device, "EDS_GUIDE_PANEL", timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_eds_dark_enable(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    enabled = bool(args["enabled"])
    await client.set_switch(
        device, "X_CCD_DARK_ENABLE",
        {"ENABLED": enabled, "DISABLED": not enabled},
    )
    return f"Dark subtraction {'enabled' if enabled else 'disabled'}"


async def _handle_eds_dark_status(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="X_CCD_DARK_STATUS", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_eds_dark_metadata(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="X_CCD_DARK_METADATA", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


# ═══════════════════════════════════════════════════════════════════════
# EDS Focuser handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_eds_focuser_aperture(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    aperture = float(args["aperture"])
    await client.set_number(device, "X_FOCUSER_APERTURE", {"APERTURE": aperture})
    return f"Focuser aperture set to {aperture} mm"


async def _handle_eds_focuser_focal_length(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    fl = float(args["focal_length"])
    await client.set_number(device, "X_FOCUSER_FOCAL_LENGTH", {"FOCAL_LENGTH": fl})
    return f"Focuser focal length set to {fl} mm"


async def _handle_eds_focuser_feedback(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    enabled = bool(args["enabled"])
    await client.set_switch(
        device, "X_FOCUSER_POSITION_FEEDBACK",
        {"ENABLED": enabled, "DISABLED": not enabled},
    )
    return f"Position feedback {'enabled' if enabled else 'disabled'}"


async def _handle_eds_focuser_ccd_lens(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    aperture = float(args["aperture"])
    fl = float(args["focal_length"])
    await client.set_number(device, "X_FOCUSER_CCD_LENS", {"APERTURE": aperture, "FOCAL_LENGTH": fl})
    return f"CCD lens pushed to focuser: aperture={aperture}mm, FL={fl}mm"


# ═══════════════════════════════════════════════════════════════════════
# LX200 Mount handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_lx200_mount_type(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    mt = args["mount_type"].upper()
    await client.set_switch(device, "X_MOUNT_TYPE", {mt: True})
    return f"Mount type set to {mt}"


async def _handle_lx200_mount_mode(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="X_MOUNT_MODE", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_lx200_force_flip(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    enabled = bool(args["enabled"])
    items = {"ENABLED": enabled, "DISABLED": not enabled}
    await client.set_switch(device, "X_FORCE_FLIP", items)
    return f"Forced meridian flip {'enabled' if enabled else 'disabled'}"


async def _handle_lx200_utc_source(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    source = args["source"].upper()
    await client.set_switch(device, "X_UTC_SOURCE", {source: True})
    return f"UTC time source set to {source}"


async def _handle_lx200_sync_time(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    await client.set_switch(device, "X_SYNC_SYSTEM_TIME", {"SYNC": True})
    return "System time synced to mount"


async def _handle_lx200_device_info(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["device"]
    props = await client.request_and_collect(device=device, prop_name="X_MOUNT_DEVICE_INFO", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


# ═══════════════════════════════════════════════════════════════════════
# Imager Agent handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_imager_start_batch(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    count = int(args["count"])
    exposure = float(args["exposure"])
    delay = float(args.get("delay", 0))
    dither_frames = int(args.get("dither_frames", 0))
    await client.set_number(agent, "AGENT_IMAGER_BATCH", {
        "COUNT": float(count),
        "EXPOSURE": exposure,
        "DELAY": delay,
        "FRAMES_TO_SKIP_BEFORE_DITHER": float(dither_frames),
    })
    await client.set_switch(agent, "AGENT_START_PROCESS", {"EXPOSURE": True})
    return f"Batch started: {count} x {exposure}s (delay={delay}s)"


async def _handle_imager_start_focus(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    exposure = float(args["exposure"])
    await client.set_number(agent, "AGENT_IMAGER_BATCH", {"EXPOSURE": exposure, "COUNT": 1})
    if "samples" in args:
        await client.set_number(agent, "AGENT_IMAGER_FOCUS", {"U_CURVE_SAMPLES": float(args["samples"])})
    if "step" in args:
        await client.set_number(agent, "AGENT_IMAGER_FOCUS", {"U_CURVE_STEP": float(args["step"])})
    if "backlash" in args:
        await client.set_number(agent, "AGENT_IMAGER_FOCUS", {"BACKLASH": float(args["backlash"])})
    await client.set_switch(agent, "AGENT_START_PROCESS", {"FOCUSING": True})
    return "Auto-focus started"


async def _handle_imager_start_sequence(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    await client.set_switch(agent, "AGENT_START_PROCESS", {"SEQUENCE": True})
    return "Sequence started"


async def _handle_imager_abort(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    await client.set_switch(agent, "AGENT_ABORT_PROCESS", {"ABORT": True})
    return "Imager process aborted"


async def _handle_imager_pause(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    if bool(args["pause"]):
        await client.set_switch(agent, "AGENT_PAUSE_PROCESS", {"PAUSE": True})
        return "Imager paused"
    else:
        await client.set_switch(agent, "AGENT_PAUSE_PROCESS", {"PAUSE": False})
        return "Imager resumed"


async def _handle_imager_download_file(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    filename = args["filename"]
    await client.set_text(agent, "AGENT_IMAGER_DOWNLOAD_FILE", {"FILE": filename})
    return f"Downloading: {filename}"


async def _handle_imager_list_files(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    await client.set_switch(agent, "AGENT_IMAGER_DOWNLOAD_FILES", {"REFRESH": True})
    props = await client.request_and_collect(device=agent, prop_name="AGENT_IMAGER_DOWNLOAD_FILES", collect_timeout=5.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


# ═══════════════════════════════════════════════════════════════════════
# Guider Agent handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_guider_start_calibration(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    if "exposure" in args:
        await client.set_number(agent, "AGENT_GUIDER_SETTINGS", {"EXPOSURE": float(args["exposure"])})
    if "cal_steps" in args:
        await client.set_number(agent, "AGENT_GUIDER_SETTINGS", {"MAX_CALIBRATION_STEPS": float(args["cal_steps"])})
    await client.set_switch(agent, "AGENT_START_PROCESS", {"CALIBRATION": True})
    return "Calibration started"


async def _handle_guider_start_guiding(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    calibrate = bool(args.get("calibrate_first", False))
    item = "CALIBRATION_AND_GUIDING" if calibrate else "GUIDING"
    await client.set_switch(agent, "AGENT_START_PROCESS", {item: True})
    return f"Guiding started{' (with calibration)' if calibrate else ''}"


async def _handle_guider_abort(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    await client.set_switch(agent, "AGENT_ABORT_PROCESS", {"ABORT": True})
    return "Guider process aborted"


async def _handle_guider_get_stats(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    props = await client.request_and_collect(device=agent, prop_name="AGENT_GUIDER_STATS", collect_timeout=3.0)
    import json
    return json.dumps([_fmt_property(p) for p in props], indent=2)


async def _handle_guider_set_dec_mode(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    mode = args["mode"].upper()
    modes = {"BOTH", "NORTH", "SOUTH", "NONE"}
    items = {m: (m == mode) for m in modes}
    await client.set_switch(agent, "AGENT_GUIDER_DEC_MODE", items)
    return f"DEC mode set to {mode}"


async def _handle_guider_set_detection_mode(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    mode = args["mode"].upper()
    mapping = {
        "SELECTION": "SELECTION",
        "WEIGHTED_SELECTION": "WEIGHTED_SELECTION",
        "DONUTS": "DONUTS",
        "CENTROID": "CENTROID",
    }
    item_name = mapping.get(mode, "SELECTION")
    modes = {"SELECTION", "WEIGHTED_SELECTION", "DONUTS", "CENTROID"}
    items = {m: (m == item_name) for m in modes}
    await client.set_switch(agent, "AGENT_GUIDER_DETECTION_MODE", items)
    return f"Detection mode set to {mode}"


async def _handle_guider_dither(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    action = args["action"].upper()
    await client.set_switch(agent, "AGENT_GUIDER_DITHER", {action: True})
    return f"Dither {action} sent"


# ═══════════════════════════════════════════════════════════════════════
# Mount Agent handlers
# ═══════════════════════════════════════════════════════════════════════

async def _handle_mount_agent_slew(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    ra = float(args["ra"])
    dec = float(args["dec"])
    track = bool(args.get("track", True))
    op = "TRACK" if track else "SLEW"
    await client.set_number(agent, "MOUNT_EQUATORIAL_COORDINATES", {"RA": ra, "DEC": dec})
    await client.set_switch(agent, "MOUNT_ON_COORDINATES_SET", {op: True})
    return f"Slewing to RA={ra}h, DEC={dec}° ({'track' if track else 'no track'})"


async def _handle_mount_agent_sync(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    ra = float(args["ra"])
    dec = float(args["dec"])
    await client.set_number(agent, "MOUNT_EQUATORIAL_COORDINATES", {"RA": ra, "DEC": dec})
    await client.set_switch(agent, "MOUNT_ON_COORDINATES_SET", {"SYNC": True})
    return f"Synced to RA={ra}h, DEC={dec}°"


async def _handle_mount_agent_park(client: IndigoClient, args: dict[str, Any]) -> str:
    await client.set_switch(args["agent_device"], "MOUNT_PARK", {"PARKED": True})
    return "Mount parking"


async def _handle_mount_agent_unpark(client: IndigoClient, args: dict[str, Any]) -> str:
    await client.set_switch(args["agent_device"], "MOUNT_PARK", {"UNPARKED": True})
    return "Mount unparked"


async def _handle_mount_agent_slew_rate(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    rate = args["rate"].upper()
    await client.set_switch(agent, "MOUNT_SLEW_RATE", {rate: True})
    return f"Slew rate set to {rate}"


async def _handle_mount_agent_move(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    direction = args["direction"].upper()
    prop_map = {
        "NORTH": ("MOUNT_MOTION_DEC", "NORTH"),
        "SOUTH": ("MOUNT_MOTION_DEC", "SOUTH"),
        "EAST": ("MOUNT_MOTION_RA", "EAST"),
        "WEST": ("MOUNT_MOTION_RA", "WEST"),
    }
    prop_name, item_name = prop_map[direction]
    await client.set_switch(agent, "MOUNT_PARK", {"UNPARKED": True})
    await client.set_switch(agent, prop_name, {item_name: True})
    msg = f"Moving {direction}"
    duration = int(args.get("duration_ms", 0))
    if duration > 0:
        import asyncio
        await asyncio.sleep(duration / 1000.0)
        await client.set_switch(agent, prop_name, {item_name: False})
        msg += f" for {duration}ms"
    return msg


async def _handle_mount_agent_stop(client: IndigoClient, args: dict[str, Any]) -> str:
    agent = args["agent_device"]
    await client.set_switch(agent, "MOUNT_ABORT_MOTION", {"ABORT_MOTION": True})
    return "Mount stopped"


async def _wait_for_property(
    client: IndigoClient,
    device: str,
    prop_name: str,
    timeout: float = 5.0,
) -> list[Property]:
    """Listen for a specific property update/definition."""
    results: list[Property] = []
    async for msg in client.listen(timeout=timeout):
        if (
            isinstance(msg, Property)
            and msg.device == device
            and msg.name == prop_name
        ):
            results.append(msg)
            if msg.state != PropertyState.BUSY:
                break
    return results


# ═══════════════════════════════════════════════════════════════════════
# Scripting Agent handlers
# ═══════════════════════════════════════════════════════════════════════
#
# Protocol reference (INDIGO agent_scripting, Duktape JS engine):
#   AGENT_SCRIPTING_ADD_SCRIPT     (text, NAME+SCRIPT)  upload & persist script
#   AGENT_SCRIPTING_SCRIPT_%d      (text, NAME+SCRIPT)  stored script slot
#   AGENT_SCRIPTING_EXECUTE_SCRIPT (switch, one per slot; item name = slot
#                                   property name, label = script name)
#   AGENT_SCRIPTING_RUN_SCRIPT     (text, SCRIPT)       run inline snippet
#   AGENT_SCRIPTING_DELETE_SCRIPT  (text, NAME)         delete stored script
# Execution is synchronous: state goes Busy -> Ok/Alert when the script
# body returns. Event-driven scripts (Sequencer.js style) keep running in
# the background afterwards; track them with indigo_script_monitor.

SCRIPTING_AGENT_SCRIPT_PREFIX = "AGENT_SCRIPTING_SCRIPT_"


async def _script_wait_state(
    client: IndigoClient,
    device: str,
    prop_name: str,
    timeout: float = 10.0,
) -> tuple[list[Property], list[str]]:
    """Listen for a property until it leaves Busy (or timeout).

    Returns (property updates, server message lines) so callers can
    surface script errors reported via indigo_send_message.
    """
    props: list[Property] = []
    messages: list[str] = []
    async for msg in client.listen(timeout=timeout):
        if isinstance(msg, Property):
            if msg.device == device and msg.name == prop_name:
                props.append(msg)
                if msg.state != PropertyState.BUSY:
                    break
        elif isinstance(msg, str):
            messages.append(msg)
    return props, messages


async def _handle_script_upload(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    name = args["name"]
    script = args["script"]
    await client.set_text(
        device, "AGENT_SCRIPTING_ADD_SCRIPT", {"NAME": name, "SCRIPT": script}
    )
    states, messages = await _script_wait_state(
        client, device, "AGENT_SCRIPTING_ADD_SCRIPT", timeout=10.0
    )
    # Locate the slot property assigned to this script.
    slot = None
    props = await client.request_and_collect(device=device, collect_timeout=3.0)
    for p in props:
        if p.name.startswith(SCRIPTING_AGENT_SCRIPT_PREFIX):
            name_item = p.get_item("NAME")
            if name_item and name_item.value == name:
                slot = p.name
                break
    import json
    return json.dumps({
        "uploaded": name,
        "slot": slot,
        "states": [_fmt_property(p) for p in states],
        "messages": messages,
    }, indent=2)


async def _handle_script_list(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    include_content = bool(args.get("include_content", False))
    props = await client.request_and_collect(device=device, collect_timeout=3.0)
    scripts = []
    for p in props:
        if p.name.startswith(SCRIPTING_AGENT_SCRIPT_PREFIX):
            entry: dict[str, Any] = {"slot": p.name}
            for item in p.items:
                if item.name == "NAME":
                    entry["name"] = item.value
                elif item.name == "SCRIPT":
                    if include_content:
                        entry["script"] = item.value
                    else:
                        entry["script_length"] = len(item.value or "")
            scripts.append(entry)
    import json
    return json.dumps({"count": len(scripts), "scripts": scripts}, indent=2)


async def _handle_script_execute(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    name = args["name"]
    timeout = float(args.get("timeout", 10.0))
    # EXECUTE_SCRIPT switch items are named by slot property (AGENT_SCRIPTING_SCRIPT_%d)
    # with the user script name as label — resolve by label.
    props = await client.request_and_collect(
        device=device, prop_name="AGENT_SCRIPTING_EXECUTE_SCRIPT", collect_timeout=3.0
    )
    target: str | None = None
    for p in props:
        if p.name != "AGENT_SCRIPTING_EXECUTE_SCRIPT":
            continue
        for item in p.items:
            if item.label == name:
                target = item.name
                break
    if target is None:
        return (
            f"Script '{name}' not found on '{device}'. "
            "Use indigo_script_list to see stored scripts."
        )
    await client.set_switch(device, "AGENT_SCRIPTING_EXECUTE_SCRIPT", {target: True})
    states, messages = await _script_wait_state(
        client, device, "AGENT_SCRIPTING_EXECUTE_SCRIPT", timeout=timeout
    )
    import json
    return json.dumps({
        "executed": name,
        "switch_item": target,
        "states": [_fmt_property(p) for p in states],
        "messages": messages,
    }, indent=2)


async def _handle_script_run(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    script = args["script"]
    timeout = float(args.get("timeout", 10.0))
    await client.set_text(device, "AGENT_SCRIPTING_RUN_SCRIPT", {"SCRIPT": script})
    states, messages = await _script_wait_state(
        client, device, "AGENT_SCRIPTING_RUN_SCRIPT", timeout=timeout
    )
    import json
    return json.dumps({
        "states": [_fmt_property(p) for p in states],
        "messages": messages,
    }, indent=2)


async def _handle_script_delete(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    name = args["name"]
    timeout = float(args.get("timeout", 10.0))
    await client.set_text(device, "AGENT_SCRIPTING_DELETE_SCRIPT", {"NAME": name})
    states, messages = await _script_wait_state(
        client, device, "AGENT_SCRIPTING_DELETE_SCRIPT", timeout=timeout
    )
    import json
    return json.dumps({
        "deleted": name,
        "states": [_fmt_property(p) for p in states],
        "messages": messages,
    }, indent=2)


async def _handle_script_monitor(client: IndigoClient, args: dict[str, Any]) -> str:
    device = args["agent_device"]
    name = args.get("name", "")
    timeout = float(args.get("timeout", 30.0))
    watch = [p.strip() for p in args.get("watch", "").split(",") if p.strip()]
    import json
    import time
    # Trigger a full enumeration so current state is pushed before we listen.
    await client.get_properties(device=device)
    states: list[dict[str, Any]] = []
    watched: list[dict[str, Any]] = []
    messages: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        async for msg in client.listen(timeout=remaining):
            if isinstance(msg, Property):
                if msg.device == device:
                    if msg.name == "AGENT_SCRIPTING_EXECUTE_SCRIPT":
                        states.append(_fmt_property(msg))
                    elif watch and msg.name in watch:
                        watched.append(_fmt_property(msg))
            elif isinstance(msg, str):
                messages.append(msg)
    return json.dumps({
        "monitored_device": device,
        "script": name or "(all scripts)",
        "execute_states": states,
        "messages": messages,
        "watched_properties": watched,
    }, indent=2)

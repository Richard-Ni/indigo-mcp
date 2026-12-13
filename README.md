# indigo-mcp

MCP (Model Context Protocol) server for **INDIGO** astronomy automation protocol.

Lets AI agents (Claude, Hermes, etc.) control telescopes, cameras, focusers, filter wheels, domes, and other astronomical equipment through the INDIGO protocol.

## Architecture

```
AI Agent ←→ MCP Protocol ←→ indigo-mcp ←→ INDIGO Server (port 7624) ←→ Hardware
```

## Quick Start

```bash
# Install
pip install -e ".[dev]"

# Run (connects to INDIGO at localhost:7624)
indigo-mcp

# Or specify host/port
indigo-mcp --host 192.168.1.100 --port 7624
```

## Configuration

Environment variables:
- `INDIGO_HOST` — INDIGO server host (default: `localhost`)
- `INDIGO_PORT` — INDIGO server port (default: `7624`)
- `INDIGO_WS` — Use WebSocket transport instead of raw TCP (default: `false`)

Or pass as CLI arguments:
```bash
indigo-mcp --host 192.168.1.100 --port 7624 --ws
```

## MCP Tools

| Tool | Description |
|------|-------------|
| `indigo_list_devices` | List all connected devices and their interfaces |
| `indigo_get_property` | Get current value of a device property |
| `indigo_set_property` | Set a device property value |
| `indigo_connect_device` | Connect to a device |
| `indigo_disconnect_device` | Disconnect from a device |
| `indigo_capture_image` | Take an exposure with a CCD |
| `indigo_plate_solve` | Capture once and return fresh WCS without syncing or moving the mount |
| `indigo_polar_axis_test` | Preview or measure the polar axis with three eight-point declination rings |
| `indigo_sky_visibility` | Read the mount site and compute the visible sky or check a J2000 target |
| `indigo_abort_exposure` | Abort an ongoing exposure |
| `indigo_slew` | Slew telescope to RA/Dec coordinates |
| `indigo_park` | Park the telescope |
| `indigo_get_coordinates` | Get current telescope coordinates |
| `indigo_set_tracking` | Enable/disable mount tracking |
| `indigo_move_focuser` | Move focuser by relative steps |
| `indigo_set_filter` | Set filter wheel slot |
| `indigo_script_upload` | Upload & persist a JavaScript script to the Scripting Agent |
| `indigo_script_list` | List scripts stored on the Scripting Agent |
| `indigo_script_execute` | Execute a stored script by name (waits for Busy→Ok/Alert) |
| `indigo_script_run` | Run an inline JS snippet (e.g. launch a Sequencer.js sequence) |
| `indigo_script_delete` | Delete a stored script |
| `indigo_script_monitor` | Monitor script execution: state changes, log messages, watched properties |

Call `indigo_plate_solve` with `{}` for the default `Plate Solve Agent`, or
`{"device":"Plate Solve Agent","timeout":240}`. Select a single related Imager
Agent with an idle, connected main camera. The solver uses its existing exposure
setting; it does not change settings, sync, or slew. A successful response gives
`ra_hours`, `dec_deg`, `epoch_year` (0 for JNow), `epoch`, `width_deg`,
`height_deg` and `angle_deg`. The wait after preflight defaults to 180 seconds.
On timeout no abort or retry is sent: inspect the agent before starting again.
Use an exclusive capture window; external clients do not share the tool's lock.

Call `indigo_sky_visibility` with `{}` for the current zenith and 24 horizon
points (azimuth from north through east, every 15 degrees). Pass a pair such
as `{"ra_hours":3.773389,"dec_deg":24.113889}` to also get geometric altitude,
azimuth and `above_horizon` for a J2000 target. Optional `at` accepts a timestamp
with a UTC offset; otherwise the MCP host's current UTC is used. The site comes
from the physical mount selected by `agent_device` (default `Mount Agent`).
The test is strictly altitude > 0, not a terrain, weather or slew safety check.

## Project Structure

```
indigo-mcp/
├── pyproject.toml
├── README.md
├── src/
│   └── indigo_mcp/
│       ├── __init__.py
│       ├── server.py      # MCP server entry point
│       ├── client.py      # INDIGO TCP/WS client
│       ├── protocol.py    # JSON message serialization/deserialization
│       └── tools.py       # MCP tool implementations
└── tests/
    └── __init__.py
```

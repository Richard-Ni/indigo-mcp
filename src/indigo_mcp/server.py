"""MCP server entry point for INDIGO protocol.

Usage:
    indigo-mcp [--host HOST] [--port PORT] [--ws]
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys

from mcp.server import Server
from mcp.server.stdio import stdio_server

from .client import IndigoClient
from .tools import TOOLS, handle_tool

logger = logging.getLogger(__name__)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MCP server for INDIGO astronomy automation"
    )
    parser.add_argument(
        "--host",
        default="localhost",
        help="INDIGO server host (default: localhost, env: INDIGO_HOST)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=7624,
        help="INDIGO server port (default: 7624, env: INDIGO_PORT)",
    )
    parser.add_argument(
        "--ws",
        action="store_true",
        help="Use WebSocket transport instead of raw TCP (default: false)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        stream=sys.stderr,
    )

    if args.ws:
        logger.warning(
            "WebSocket mode requested but not yet implemented; "
            "falling back to raw TCP JSON"
        )

    server = Server("indigo-mcp")

    @server.list_tools()
    async def list_tools() -> list:
        return TOOLS

    @server.call_tool()
    async def call_tool(name: str, arguments: dict) -> list:
        async with IndigoClient(args.host, args.port) as client:
            return await handle_tool(client, name, arguments)

    async def run() -> None:
        async with stdio_server() as (read_stream, write_stream):
            logger.info(
                "indigo-mcp starting — connecting to %s:%d",
                args.host,
                args.port,
            )
            await server.run(
                read_stream, write_stream, server.create_initialization_options()
            )

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        logger.info("indigo-mcp stopped")


if __name__ == "__main__":
    main()

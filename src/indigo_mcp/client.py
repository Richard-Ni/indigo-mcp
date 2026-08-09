"""INDIGO TCP/WebSocket client — connects to an INDIGO server on port 7624."""

from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

from .protocol import (
    INDIGO_VERSION_2_0,
    Property,
    build_get_properties,
    build_new_switch,
    build_new_number,
    build_new_text,
    parse_message,
)

logger = logging.getLogger(__name__)


class IndigoClient:
    """Async client for INDIGO JSON wire protocol.

    Usage::

        client = IndigoClient("localhost", 7624)
        async with client:
            async for prop in client.listen():
                if prop.name == "CONNECTION":
                    ...
    """

    def __init__(self, host: str = "localhost", port: int = 7624):
        self.host = host
        self.port = port
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buffer = b""

    async def connect(self) -> None:
        """Open TCP connection to INDIGO server."""
        self._reader, self._writer = await asyncio.open_connection(
            self.host, self.port
        )
        logger.info("Connected to INDIGO at %s:%d", self.host, self.port)

    async def disconnect(self) -> None:
        """Close the connection."""
        if self._writer:
            self._writer.close()
            await self._writer.wait_closed()
            self._writer = None
            self._reader = None
            logger.info("Disconnected from INDIGO")

    async def __aenter__(self) -> IndigoClient:
        await self.connect()
        return self

    async def __aexit__(self, *args) -> None:
        await self.disconnect()

    async def send_raw(self, data: str | bytes) -> None:
        """Send raw data to the server."""
        if not self._writer:
            raise RuntimeError("Not connected")
        if isinstance(data, str):
            data = data.encode("utf-8")
        self._writer.write(data)
        await self._writer.drain()

    async def get_properties(
        self,
        version: int = INDIGO_VERSION_2_0,
        device: str = "",
        prop_name: str = "",
    ) -> None:
        """Send getProperties request."""
        msg = build_get_properties(version, device, prop_name)
        await self.send_raw(msg)

    async def set_switch(
        self, device: str, prop_name: str, items: dict[str, bool]
    ) -> None:
        """Send newSwitchVector."""
        msg = build_new_switch(device, prop_name, items)
        await self.send_raw(msg)

    async def set_number(
        self,
        device: str,
        prop_name: str,
        items: dict[str, float],
        targets: dict[str, float] | None = None,
    ) -> None:
        """Send newNumberVector."""
        msg = build_new_number(device, prop_name, items, targets)
        await self.send_raw(msg)

    async def set_text(
        self, device: str, prop_name: str, items: dict[str, str]
    ) -> None:
        """Send newTextVector."""
        msg = build_new_text(device, prop_name, items)
        await self.send_raw(msg)

    async def listen(
        self, timeout: float = 5.0
    ) -> AsyncIterator[Property | str]:
        """Generator yielding parsed INDIGO messages.

        Yields:
            Property objects for property messages, str for plain messages.
        """
        if not self._reader:
            raise RuntimeError("Not connected")

        while True:
            try:
                line = await asyncio.wait_for(
                    self._reader.readline(), timeout=timeout
                )
            except asyncio.TimeoutError:
                break

            if not line:
                break  # EOF

            line_str = line.decode("utf-8").strip()
            if not line_str:
                continue

            result = parse_message(line_str)
            if result is not None:
                if isinstance(result, str):
                    yield result
                else:
                    yield result

    async def request_and_collect(
        self,
        device: str = "",
        prop_name: str = "",
        collect_timeout: float = 3.0,
    ) -> list[Property]:
        """Send getProperties and collect all responses.

        Returns list of Property definitions/updates.
        """
        await self.get_properties(device=device, prop_name=prop_name)
        results: list[Property] = []
        async for msg in self.listen(timeout=collect_timeout):
            if isinstance(msg, Property):
                results.append(msg)
        return results

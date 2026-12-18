"""INDIGO TCP/WebSocket client — connects to an INDIGO server on port 7624."""

from __future__ import annotations

import asyncio
import codecs
import json
import logging
from collections.abc import AsyncGenerator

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
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")()

    async def connect(self) -> None:
        """Open TCP connection to INDIGO server."""
        # Drop any partial message from a previous session.
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        self._reader, self._writer = await asyncio.open_connection(
            self.host, self.port
        )
        logger.info("Connected to INDIGO at %s:%d", self.host, self.port)

    async def disconnect(self) -> None:
        """Close the connection."""
        writer = self._writer
        self._writer = None
        self._reader = None
        self._buffer = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")()
        if writer:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception as exc:  # noqa: BLE001 - a dead socket must not block cleanup
                logger.debug("Ignoring close error: %r", exc)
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
    ) -> AsyncGenerator[Property | str, None]:
        """Generator yielding parsed INDIGO messages.

        Yields:
            Property objects for property messages, str for plain messages.
        """
        if not self._reader:
            raise RuntimeError("Not connected")

        decoder = json.JSONDecoder()
        # INDIGO TCP sends consecutive JSON objects without line delimiters.
        while True:
            self._buffer = self._buffer.lstrip()
            if self._buffer:
                try:
                    _, end = decoder.raw_decode(self._buffer)
                except json.JSONDecodeError:
                    pass
                else:
                    message, self._buffer = self._buffer[:end], self._buffer[end:]
                    result = parse_message(message)
                    if isinstance(result, (Property, str)):
                        yield result
                    continue
            try:
                chunk = await asyncio.wait_for(self._reader.read(65536), timeout=timeout)
            except asyncio.TimeoutError:
                break
            if not chunk:
                self._buffer += self._decoder.decode(b"", final=True)
                if self._buffer.strip():
                    raise ValueError("Incomplete INDIGO JSON message at EOF")
                break
            self._buffer += self._decoder.decode(chunk)
            if len(self._buffer) > 16 * 1024 * 1024:
                raise ValueError("INDIGO JSON message exceeds receive limit")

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
        loop = asyncio.get_running_loop()
        deadline = loop.time() + collect_timeout
        messages = self.listen(timeout=collect_timeout)
        try:
            while (remaining := deadline - loop.time()) > 0:
                try:
                    msg = await asyncio.wait_for(anext(messages), remaining)
                except (StopAsyncIteration, asyncio.TimeoutError):
                    break
                if isinstance(msg, Property) and (not device or msg.device == device) and (not prop_name or msg.name == prop_name):
                    results.append(msg)
        finally:
            await messages.aclose()
        return results

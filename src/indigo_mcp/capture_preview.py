"""Capture and retrieve a JPEG preview using INDIGO property events."""
from __future__ import annotations

import asyncio
import http.client
import math
import re
from contextlib import aclosing
from typing import AsyncIterator

from .client import IndigoClient
from .protocol import Property, PropertyState


async def wait_for_preview(events: AsyncIterator[Property | str], device: str, timeout: float) -> str:
    deadline = asyncio.get_running_loop().time() + timeout
    exposed = preview_started = completed = False
    url = None
    while True:
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError('Exposure preview timed out')
        try:
            msg = await asyncio.wait_for(anext(events), remaining)
        except StopAsyncIteration as exc:
            raise TimeoutError('Exposure ended without a new preview') from exc
        if not isinstance(msg, Property) or msg.device != device or msg.is_definition:
            continue
        if msg.name == 'CCD_EXPOSURE':
            if msg.state == PropertyState.ALERT:
                raise RuntimeError('Exposure failed')
            if msg.state == PropertyState.BUSY:
                exposed = True
            elif exposed and msg.state == PropertyState.OK:
                completed = True
        elif msg.name == 'CCD_PREVIEW_IMAGE' and exposed:
            if msg.state == PropertyState.ALERT:
                raise RuntimeError('Preview generation failed')
            if msg.state == PropertyState.BUSY:
                preview_started = True
            elif preview_started and msg.state == PropertyState.OK:
                item = msg.get_item('IMAGE')
                if item and isinstance(item.value, str) and item.value:
                    url = item.value
        if completed and url:
            return url


def download_preview(host: str, port: int, path: str) -> bytes:
    # Only fetch the JPEG BLOB returned by the connected INDIGO server.
    if not re.fullmatch(r'/blob/0x[0-9a-fA-F]+\.(?:jpeg|jpg)', path):
        raise ValueError('Unsupported preview URL')
    conn = http.client.HTTPConnection(host, port, timeout=10)
    try:
        conn.request('GET', path)
        response = conn.getresponse()
        if response.status != 200:
            raise RuntimeError(f'Preview download returned HTTP {response.status}')
        limit = 16 * 1024 * 1024
        data = response.read(limit + 1)
        if len(data) > limit or not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
            raise ValueError('Missing, oversized, or invalid JPEG preview')
        return data
    finally:
        conn.close()


async def capture_preview(client: IndigoClient, device: str, exposure: float) -> bytes:
    if not math.isfinite(exposure) or exposure <= 0 or exposure > 600:
        raise ValueError('Exposure must be in (0, 600] seconds')
    for name in ('CONNECTION', 'CCD_EXPOSURE', 'CCD_STREAMING', 'CCD_PREVIEW_IMAGE'):
        props = await client.request_and_collect(device=device, prop_name=name)
        if name == 'CCD_STREAMING' and not props:
            continue
        if not props or props[-1].state not in (PropertyState.OK, PropertyState.IDLE):
            raise RuntimeError(f'{device}.{name} unavailable or not idle')
        if name == 'CONNECTION':
            item = props[-1].get_item('CONNECTED')
            if not item or item.value is not True:
                raise RuntimeError('Camera is not connected')
    await client.set_number(device, 'CCD_EXPOSURE', {'EXPOSURE': exposure})
    async with aclosing(client.listen(timeout=exposure + 30)) as events:
        path = await wait_for_preview(events, device, exposure + 30)
    return await asyncio.wait_for(asyncio.to_thread(download_preview, client.host, client.port, path), 15)

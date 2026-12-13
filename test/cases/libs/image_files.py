"""Structural inspectors for the INDIGO image formats the EDS camera can write."""

from __future__ import annotations

import re
import struct

FITS_RECORD = 2880
RAW_SIGNATURES = {b"RAW1": ("mono8", 1), b"RAW2": ("mono16", 2), b"RAW3": ("rgb24", 3), b"RAW6": ("rgb48", 6)}


class ImageFormatError(ValueError):
    """Raised when a file does not match the format it claims to be."""


def inspect_fits(head: bytes, file_size: int | None = None) -> dict:
    """Describe a FITS file from its first header record."""
    if not head.startswith(b"SIMPLE"):
        raise ImageFormatError(f"not a FITS file: leading bytes {head[:16]!r}")
    text = head[:FITS_RECORD].decode("ascii", "replace")
    cards = {}
    for start in range(0, len(text) - 79, 80):
        card = text[start : start + 80]
        key = card[:8].strip()
        if not key or key in cards:
            continue
        if card[8:10] == "= ":
            raw = card[10:]
            value = raw.split("/")[0].strip()
            cards[key] = value
    result = {
        "kind": "fits",
        "simple": cards.get("SIMPLE"),
        "bitpix": _as_int(cards.get("BITPIX")),
        "naxis": _as_int(cards.get("NAXIS")),
        "naxis1": _as_int(cards.get("NAXIS1")),
        "naxis2": _as_int(cards.get("NAXIS2")),
        "naxis3": _as_int(cards.get("NAXIS3")),
        "extend": cards.get("EXTEND"),
        "header_record": cards.get("SIMPLE") is not None,
        "file_size": file_size,
    }
    if result["bitpix"]:
        axes = result["naxis"] or 0
        pixels = (result["naxis1"] or 0) * (result["naxis2"] or 0) * ((result["naxis3"] or 1) if axes >= 3 else 1)
        result["expected_pixels"] = pixels
        result["data_bytes"] = pixels * abs(result["bitpix"]) // 8
    if file_size is not None:
        result["size_is_record_multiple"] = file_size % FITS_RECORD == 0
    return result


def inspect_xisf(head: bytes, file_size: int | None = None) -> dict:
    """Describe an XISF file: signature, header length and the Image element."""
    if len(head) < 16 or head[:8] != b"XISF0100":
        raise ImageFormatError(f"not an XISF file: leading bytes {head[:8]!r}")
    header_length = struct.unpack("<I", head[12:16])[0]
    xml = head[16 : 16 + 65536].decode("utf-8", "replace")
    image = re.search(r"<Image\b[^>]*>", xml)
    attributes = {}
    if image:
        for match in re.finditer(r"(\w+)\s*=\s*'([^']*)'", image.group(0)):
            attributes[match.group(1)] = match.group(2)
    geometry = attributes.get("geometry", "")
    width, height, channels = (None, None, None)
    if geometry.count(":") >= 1:
        parts = geometry.split(":")
        width, height = _as_int(parts[0]), _as_int(parts[1])
        channels = _as_int(parts[2]) if len(parts) > 2 else None
    return {
        "kind": "xisf",
        "signature": head[:8].decode("ascii", "replace"),
        "header_length": header_length,
        "image_element": bool(image),
        "image_width": width,
        "image_height": height,
        "image_channels": channels,
        "sample_format": attributes.get("sampleFormat"),
        "color_space": attributes.get("colorSpace"),
        "attachment": attributes.get("location"),
        "file_size": file_size,
    }


def inspect_raw(head: bytes, file_size: int | None = None) -> dict:
    """Describe an INDIGO RAW file: 4 byte signature, u32 width, u32 height."""
    signature = head[:4]
    if signature not in RAW_SIGNATURES:
        raise ImageFormatError(f"not an INDIGO RAW file: leading bytes {signature!r}")
    width, height = struct.unpack("<2I", head[4:12])
    label, bytes_per_pixel = RAW_SIGNATURES[signature]
    return {
        "kind": "raw",
        "signature": signature.decode("ascii", "replace"),
        "pixel_layout": label,
        "bytes_per_pixel": bytes_per_pixel,
        "image_width": width,
        "image_height": height,
        "header_bytes": 12,
        "payload_bytes": width * height * bytes_per_pixel,
        "file_size": file_size,
        "trailer_bytes": None if file_size is None else file_size - 12 - width * height * bytes_per_pixel,
    }


def inspect_jpeg(head: bytes, tail: bytes, file_size: int | None = None) -> dict:
    """Describe a JPEG file by its start-of-image and end-of-image markers."""
    if not head.startswith(b"\xff\xd8"):
        raise ImageFormatError(f"not a JPEG file: leading bytes {head[:4]!r}")
    has_jfif = b"JFIF\x00" in head[:32]
    soi = head[:2] == b"\xff\xd8"
    eoi = tail.endswith(b"\xff\xd9") or b"\xff\xd9" in tail[-64:]
    width = height = None
    index = head.find(b"\xff\xc0")
    if index < 0:
        index = head.find(b"\xff\xc2")
    if index >= 0 and len(head) >= index + 9:
        height, width = struct.unpack(">2H", head[index + 5 : index + 9])
    return {
        "kind": "jpeg",
        "soi": soi,
        "eoi": eoi,
        "jfif": has_jfif,
        "image_width": width,
        "image_height": height,
        "file_size": file_size,
    }


def _as_int(value) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None

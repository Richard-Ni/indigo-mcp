"""Minimal TIFF/DNG inspector used by the Robot Framework suites.

Only the structures needed to prove that a file is a TIFF or a DNG raw image are
read: the TIFF header, IFD0 (DNG tags, preview image) and the SubIFDs (raw data).
Files reach the inspector through small byte windows, because the writer may place
the IFD at the end of the file and a raw frame is far larger than one read.
"""

from __future__ import annotations

import struct

DNG_TAGS = {
    0xC612: "DNGVersion",
    0xC613: "DNGBackwardVersion",
    0xC614: "UniqueCameraModel",
    0xC621: "ColorMatrix1",
    0xC628: "AsShotNeutral",
    0xC65A: "CalibrationIlluminant1",
}

IMAGE_TAGS = {
    0x0100: "ImageWidth",
    0x0101: "ImageLength",
    0x0102: "BitsPerSample",
    0x0103: "Compression",
    0x0106: "PhotometricInterpretation",
    0x0115: "SamplesPerPixel",
    0x0131: "Software",
    0x828D: "CFARepeatPatternDim",
    0x828E: "CFAPattern",
    0xC61A: "BlackLevel",
    0xC61D: "WhiteLevel",
}

TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}

TEXT_TAGS = {0x0131, 0xC614}


class TiffError(ValueError):
    """Raised when the buffer is not a readable TIFF/DNG structure."""


class Window:
    """A byte range of a file, addressed with absolute file offsets."""

    def __init__(self, data: bytes, base: int = 0) -> None:
        self.data = data
        self.base = base

    def read(self, offset: int, length: int) -> bytes | None:
        start = offset - self.base
        if start < 0 or start + length > len(self.data):
            return None
        return self.data[start : start + length]


class SparseFile:
    """Several windows of the same file; ranges outside them read as unavailable."""

    def __init__(self, *windows: Window) -> None:
        self.windows = [window for window in windows if window.data]

    def read(self, offset: int, length: int) -> bytes | None:
        for window in self.windows:
            chunk = window.read(offset, length)
            if chunk is not None:
                return chunk
        return None

    def require(self, offset: int, length: int, what: str) -> bytes:
        chunk = self.read(offset, length)
        if chunk is None:
            raise TiffError(f"{what} at offset {offset} is outside the read windows")
        return chunk


def _ifd(source: SparseFile, offset: int, endian: str) -> dict:
    count = struct.unpack(endian + "H", source.require(offset, 2, "IFD entry count"))[0]
    entries = {}
    for index in range(count):
        base = offset + 2 + 12 * index
        raw = source.require(base, 12, f"IFD entry {index}")
        tag, kind, items = struct.unpack(endian + "HHI", raw[:8])
        entries[tag] = {"type": kind, "count": items, "value": raw[8:12]}
    return entries


def _value_bytes(source: SparseFile, endian: str, entry: dict) -> bytes:
    size = TYPE_SIZES.get(entry["type"])
    if size is None:
        raise TiffError(f"unsupported TIFF type {entry['type']}")
    total = size * entry["count"]
    if total <= 4:
        return entry["value"][:total]
    pointer = struct.unpack(endian + "I", entry["value"])[0]
    return source.require(pointer, total, "TIFF value")


def _numbers(source: SparseFile, endian: str, entry: dict) -> list:
    data = _value_bytes(source, endian, entry)
    count, kind = entry["count"], entry["type"]
    if kind == 1:
        return list(data)
    if kind == 3:
        return list(struct.unpack(endian + f"{count}H", data))
    if kind == 4:
        return list(struct.unpack(endian + f"{count}I", data))
    if kind in (5, 10):
        pairs = struct.unpack(endian + f"{count * 2}I", data)
        return [pairs[i] / pairs[i + 1] if pairs[i + 1] else 0.0 for i in range(0, len(pairs), 2)]
    raise TiffError(f"unsupported TIFF type {kind} for a numeric read")


def _text(source: SparseFile, endian: str, entry: dict) -> str:
    return _value_bytes(source, endian, entry).split(b"\x00")[0].decode("ascii", "replace")


def _summarise(source: SparseFile, endian: str, entries: dict, wanted: dict) -> dict:
    out = {}
    for tag, name in wanted.items():
        if tag not in entries:
            continue
        entry = entries[tag]
        if tag in TEXT_TAGS or entry["type"] == 2:
            out[name] = _text(source, endian, entry)
        elif entry["type"] == 1:
            out[name] = ".".join(str(part) for part in _value_bytes(source, endian, entry))
        else:
            numbers = _numbers(source, endian, entry)
            out[name] = numbers if len(numbers) > 1 else numbers[0]
    return out


def inspect_tiff(source: SparseFile, total_size: int | None = None) -> dict:
    """Describe a TIFF file: header, IFD0 fields and any SubIFDs."""
    header = source.require(0, 8, "TIFF header")
    if header[:2] == b"II":
        endian = "<"
    elif header[:2] == b"MM":
        endian = ">"
    else:
        raise TiffError(f"not a TIFF file: leading bytes {header[:2]!r}")
    if struct.unpack(endian + "H", header[2:4])[0] != 42:
        raise TiffError("not a TIFF file: missing the 42 magic number")
    ifd0_offset = struct.unpack(endian + "I", header[4:8])[0]
    ifd0 = _ifd(source, ifd0_offset, endian)
    result = {
        "magic": header[:4].hex(),
        "byte_order": "little" if endian == "<" else "big",
        "ifd0_offset": ifd0_offset,
        "file_size": total_size,
        "ifd0": _summarise(source, endian, ifd0, {**DNG_TAGS, **IMAGE_TAGS}),
    }
    result["is_dng"] = "DNGVersion" in result["ifd0"]
    subifds = []
    if 0x014A in ifd0:
        for offset in _numbers(source, endian, ifd0[0x014A]):
            subifds.append({"offset": offset, **_summarise(source, endian, _ifd(source, offset, endian), IMAGE_TAGS)})
    result["subifds"] = subifds
    return result


def inspect_dng(raw: bytes) -> dict:
    """Describe a DNG file from one leading buffer (small preview files only)."""
    return inspect_tiff(SparseFile(Window(raw, 0)), len(raw))

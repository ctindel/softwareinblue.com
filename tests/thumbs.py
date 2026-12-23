"""Tiny image files with a real header, for tests of the thumbnail size and shape check."""
from __future__ import annotations

import struct
import zlib


def png_bytes(width: int, height: int, pad: int = 0, total: int | None = None) -> bytes:
    """A PNG signature and IHDR (the only part the driver reads), then `pad` filler bytes (or up to `total` bytes)."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + struct.pack(">I", zlib.crc32(b"IHDR" + ihdr))
    head = b"\x89PNG\r\n\x1a\n" + chunk
    return head + b"\0" * (total - len(head) if total is not None else pad)


def jpg_bytes(width: int, height: int) -> bytes:
    """A JPEG with SOI, one APP0, and a baseline SOF0 header (no image data)."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0\x01\x01\0\0\x01\0\x01\0\0"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3) + b"\x01\x22\0\x02\x11\x01\x03\x11\x01"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"

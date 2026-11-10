"""Rocksmith PSARC archives.

The layout was cross-checked against RS2IR Converter and RocksmithToolkit.
See THIRD_PARTY.md.
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

from Crypto.Cipher import AES

from .chart import ImportFailure

ENTRY_SIZE = 30
MAX_TOC = 32 * 1024 * 1024
MAX_ENTRY = 512 * 1024 * 1024


class Psarc:
    """Read just the requested archive entries, without unpacking the whole DLC."""

    KEY = bytes.fromhex("C53DB23870A1A2F71CAE64061FDD0E1157309DC85204D4C5BFDF25090DF2572C")

    def __init__(self, path: Path):
        self.path = path
        self.size = path.stat().st_size
        with path.open("rb") as file:
            header = file.read(32)
            if len(header) != 32 or header[:4] != b"PSAR":
                raise ImportFailure("This is not a Rocksmith PSARC archive.")
            _, _, codec, toc_size, entry_size, count, self.block_size, flags = struct.unpack(">4sI4sIIIII", header)
            if codec != b"zlib" or entry_size != ENTRY_SIZE or not 0 < count < 100000 or not 0 < self.block_size <= 65536:
                raise ImportFailure("Unsupported PSARC archive layout.")
            if not 32 + count * ENTRY_SIZE <= toc_size <= min(self.size, MAX_TOC):
                raise ImportFailure("Invalid PSARC table of contents.")
            toc = file.read(toc_size - 32)
        if flags & 4:
            toc = AES.new(self.KEY, AES.MODE_CFB, iv=bytes(16), segment_size=128).decrypt(toc)
        # Each entry: first block index, uncompressed size, file offset.
        self.entries = []
        for i in range(count):
            entry = toc[i * ENTRY_SIZE:(i + 1) * ENTRY_SIZE]
            self.entries.append((int.from_bytes(entry[16:20], "big"),
                                 int.from_bytes(entry[20:25], "big"),
                                 int.from_bytes(entry[25:30], "big")))
        table = toc[count * ENTRY_SIZE:]
        self.blocks = [int.from_bytes(table[i:i + 2], "big") for i in range(0, len(table) - 1, 2)]
        names = self.read_index(0).decode("utf-8").splitlines()
        if len(names) != count - 1:
            raise ImportFailure("Invalid PSARC filename table.")
        self.files = {name: index + 1 for index, name in enumerate(names)}

    def read_index(self, index: int) -> bytes:
        first, size, offset = self.entries[index]
        if size > MAX_ENTRY or offset > self.size:
            raise ImportFailure("The PSARC entry is invalid or too large.")
        result = bytearray()
        with self.path.open("rb") as file:
            file.seek(offset)
            for block in range(math.ceil(size / self.block_size)):
                if first + block >= len(self.blocks):
                    raise ImportFailure("The PSARC block table is truncated.")
                packed = self.blocks[first + block]
                expected = min(self.block_size, size - len(result))
                # A zero length marks a full block that is stored as is.
                data = file.read(packed or expected)
                if packed:
                    try:
                        data = zlib.decompress(data)
                    except zlib.error:
                        if len(data) != expected:
                            raise ImportFailure("A PSARC data block could not be decoded.") from None
                result.extend(data)
        if len(result) != size:
            raise ImportFailure("The PSARC entry is truncated.")
        return bytes(result)

    def read(self, name: str) -> bytes:
        return self.read_index(self.files[name])

"""Extract the supported vertex module from a private Fossilize database."""

import argparse
import hashlib
import struct
import zlib
from pathlib import Path

MODULE = b"0000000000000000000000047b1bdc5c1c85b5f4"
SOURCE = "e86acc02d532d5b2f4325b8ce3fc18fde0d0ae0beb1d554b49a797e4883d9569"
BINARY = "be1fcf75b2bd8bce610bb92f1c2d7191417a1427493dc0692443bb54772ed8d2"


def extract(database):
    if database.read(16) != b"\x81FOSSILIZEDB\x00\x00\x00\x06":
        raise ValueError("expected Fossilize stream version 6")
    while header := database.read(56):
        key, size, mode, _, length = struct.unpack("<40s4I", header)
        if key != MODULE:
            database.seek(size, 1)
            continue
        if mode not in (1, 2) or max(size, length) > 1 << 20:
            raise ValueError("invalid module record")
        data = database.read(size)
        if mode == 2:
            data = zlib.decompressobj().decompress(data, 1 << 20)
        code = bytearray()
        word = shift = 0
        for byte in data.split(b"\0", 1)[1]:
            word |= (byte & 127) << shift
            if byte < 128:
                code += word.to_bytes(4, "little")
                word = shift = 0
            else:
                shift += 7
                if shift > 28:
                    raise ValueError("invalid varint")
        if shift or hashlib.sha256(code).hexdigest() != SOURCE:
            raise ValueError("wrong shader")
        return code
    raise ValueError("module missing from cache")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.database.open("rb") as f:
        shader = extract(f)
    with args.output.open("xb") as out:
        out.write(shader)

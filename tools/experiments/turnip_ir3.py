"""Read compiler counters for specific DD-Turnip 1.4.2 variants from idle Mesa DB or single-file caches."""

import argparse
import ctypes
from functools import lru_cache
import json
from pathlib import Path
import re
from struct import Struct
import sys
import zlib


FOZ_MAGIC = b"\x81FOSSILIZEDB\x00\x00\x00\x06"
FOZ_RECORD = Struct("<40s4I")
HEADER = Struct("<8sIQ")
ENTRY = Struct("<32xII")
ITEM = Struct("<III")
# ir3_shader_variant stores ir3_info immediately before blake3_str in Mesa 65315b54f0.
INFO = Struct("<11Ibb2xIbB4B2x6I8I")
LIMIT = 32 << 20


def crc(data):
    return zlib.crc32(data) ^ 0xffffffff


@lru_cache(maxsize=1)
def zstd_decoder():
    if sys.platform == "darwin":
        from ctypes.util import find_library
        library = find_library("zstd") or "libzstd.dylib"
    else:
        library = "libzstd.so.1"
    decode = ctypes.CDLL(library).ZSTD_decompress
    decode.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t]
    decode.restype = ctypes.c_size_t
    return decode


def unpack_item(blob):
    match = re.match(rb"\x01([0-9a-fA-F]{32})\0Turnip Adreno \(TM\) 840[^\0]*\0\x08.{8}", blob, re.S)
    if not match:
        return None
    offset = (match.end() + 3) & ~3
    kind, checksum, size = ITEM.unpack_from(blob, offset)
    if kind != 0:
        return None
    compressed = blob[offset + ITEM.size:]
    if not 0 < size <= LIMIT or crc(compressed) != checksum:
        raise ValueError("invalid Mesa item size or checksum")
    if compressed.startswith(b"\x28\xb5\x2f\xfd"):
        dst = ctypes.create_string_buffer(size)
        if zstd_decoder()(dst, size, compressed, len(compressed)) != size:
            raise ValueError("invalid zstd item")
        data = dst.raw
    else:
        stream = zlib.decompressobj()
        data = stream.decompress(compressed, size + 1)
        if len(data) != size or not stream.eof or stream.unused_data:
            raise ValueError("invalid zlib item")
    return match[1].decode(), data


def variants(stream):
    prefix = stream.read(len(FOZ_MAGIC))
    if prefix == FOZ_MAGIC:
        while record := stream.read(FOZ_RECORD.size):
            if len(record) != FOZ_RECORD.size:
                raise ValueError("truncated Fossilize header")
            key, size, encoding, checksum, length = FOZ_RECORD.unpack(record)
            if not re.fullmatch(rb"[0-9a-fA-F]{40}", key) or encoding != 1 or size != length or not 0 < size <= LIMIT:
                raise ValueError("expected uncompressed Mesa foz_cache.foz")
            blob = stream.read(size)
            if len(blob) != size or (checksum and crc(blob) != checksum):
                raise ValueError("truncated or corrupt Fossilize entry")
            item = unpack_item(blob)
            if item is not None:
                yield item
        return
    header = prefix + stream.read(HEADER.size - len(prefix))
    if len(header) != HEADER.size:
        raise ValueError("truncated Mesa header")
    magic, version, uuid = HEADER.unpack(header)
    if magic != b"MESA_DB\0" or version != 1 or not uuid:
        raise ValueError("expected a Mesa v1 cache database")
    while record := stream.read(ENTRY.size):
        checksum, size = ENTRY.unpack(record)
        if not 0 < size <= LIMIT:
            raise ValueError("invalid or oversized entry")
        blob = stream.read(size)
        if len(blob) != size or crc(blob) != checksum:
            raise ValueError("truncated or corrupt entry")
        item = unpack_item(blob)
        if item is not None:
            yield item


def counters(data, offset):
    if offset < INFO.size:
        raise ValueError("truncated IR3 statistics")
    v = INFO.unpack_from(data, offset - INFO.size)
    if not (0 < v[2] * 4 <= v[0] <= len(data) and v[3] and -1 <= v[11] < 64
            and -1 <= v[12] < 64 and v[14] > 0 and v[15] in (32, 64, 128)):
        raise ValueError("unexpected IR3 layout")
    return dict(instructions=v[3], preamble=v[4], nops=v[5], loops=v[8],
                privateStores=v[9], privateLoads=v[10], fullRegisters=v[11] + 1,
                halfRegisters=v[12] + 1, maxWaves=v[14], subgroupSize=v[15],
                estimatedSsStalls=v[22], estimatedSyStalls=v[23])


def inspect_cache(files, ids):
    if not ids or any(not re.fullmatch("[a-f0-9]{64}", key) for key in ids):
        raise ValueError("expected full lowercase BLAKE3 identifiers")
    pattern = re.compile(b"(" + b"|".join(key.encode() for key in ids) + b")\0")
    results = {}
    entries = 0
    for path in files:
        with path.open("rb") as stream:
            for driver, data in variants(stream):
                entries += 1
                for match in pattern.finditer(data):
                    key = match[1].decode()
                    stats = counters(data, match.start())
                    group = results.setdefault(key, {})
                    if group.setdefault(driver, stats) != stats:
                        raise ValueError(f"conflicting counters for {key}")
    return dict(decoded=entries, shaders=results, missing=sorted(set(ids) - results.keys()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ids", nargs="+")
    parser.add_argument("--db", action="append", type=Path, required=True)
    args = parser.parse_args()
    result = inspect_cache(args.db, args.ids)
    print(json.dumps(result, indent=2))
    if result["missing"]:
        sys.exit(1)

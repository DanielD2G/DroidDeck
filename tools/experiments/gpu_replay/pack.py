"""Build a private indexed vertex workload from Turnip snapshots."""

import argparse
import json
import re
import struct
from pathlib import Path


EXTENTS = (8, 2, 4, 4, 4, 8, 8, 8, 8, 1, 4)


def pack(root, dest):
    payload = bytearray()
    resources = {}
    spans = []
    table = []
    records = []
    expected = unique = 0
    frame = None
    configs = sorted(root.glob("[0-9][0-9].txt"))
    if not 1 <= len(configs) <= 48:
        raise ValueError("expected 1-48 draws")
    for i, text in enumerate(configs):
        lines = text.read_text().splitlines()
        if text.name != f"{i:02d}.txt" or not lines or lines[-1] != "end":
            raise ValueError("incomplete draw")
        fields = {}
        buffers = {}
        for line in lines:
            kind, *args = line.split()
            if kind == "buffer":
                slot, filename, stride = args
                slot = int(slot)
                if slot in buffers:
                    raise ValueError("duplicate slot")
                buffers[slot] = (filename, int(stride))
            elif kind in ("draw", "pc", "span"):
                if kind in fields:
                    raise ValueError("duplicate draw metadata")
                fields[kind] = list(map(int, args))
            elif kind not in ("descriptor", "fs", "vertex", "end"):
                raise ValueError(line)
        if set(buffers) != set(range(-1, 11)) | set(range(20, 30)):
            raise ValueError("missing buffers")
        if set(fields) != {"pc", "draw", "span"} or len(fields["span"]) != 2:
            raise ValueError("incomplete metadata")
        seq, count, instances, _, vertex, base, width = fields["draw"]
        if frame is None:
            frame = seq
        if (
            frame != seq
            or width not in (2, 4)
            or count % 3
            or not 0 < count <= 1000000
            or not 0 < instances <= 65536
        ):
            raise ValueError("invalid draw")
        if len(fields["pc"]) != 7:
            raise ValueError("push constant layout")
        ids = []
        for slot, (filename, stride) in sorted(buffers.items()):
            match = re.fullmatch(r"[0-9a-f]+-([0-9]+)\.bin", filename)
            source = root / filename
            if not match or source.is_symlink() or not 0 < source.stat().st_size == int(match[1]) <= 96 << 20:
                raise ValueError("invalid snapshot")
            is_vertex = 0 <= slot < 11
            required = (fields["span"][1] + vertex) * stride + EXTENTS[slot] if is_vertex else 0
            if is_vertex and (not 0 < stride <= 2048 or not 0 < required <= int(match[1])):
                raise ValueError("invalid vertex stream")
            key = (filename, slot == -1, required)
            if key not in resources:
                blob = source.read_bytes()
                if 0 <= slot < 11:
                    # Adjacent attributes can start inside the same interleaved stream.
                    blob = blob[:required]
                address = int(filename.split("-")[0], 16)
                offset = None
                if 0 <= slot < 11:
                    for va, start, length in spans:
                        delta = address - va
                        if (
                            0 <= delta
                            and delta + len(blob) <= length
                            and payload[start + delta : start + delta + len(blob)] == blob
                        ):
                            offset = start + delta
                            break
                if offset is None:
                    payload.extend(bytes(-len(payload) % 256))
                    offset = len(payload)
                    if 0 <= slot < 11:
                        payload.extend(bytes(address % 64))
                        offset = len(payload)
                        blob = source.read_bytes()
                        spans.append((address, offset, len(blob)))
                    payload.extend(blob)
                resources[key] = len(table)
                table.append((offset, len(blob)))
                if len(payload) > 480 << 20:
                    raise ValueError("workload too large")
            ids.append(resources[key])
        start, size = table[ids[0]]
        if size != count * width:
            raise ValueError("index count")
        indices = struct.unpack_from(f"<{count}{'H' if width == 2 else 'I'}", payload, start)
        if [min(indices), max(indices)] != fields["span"] or min(indices) + vertex < 0:
            raise ValueError("index range")
        strides = [buffers[j][1] for j in range(11)]
        for j, extent in enumerate(EXTENTS):
            if (
                not 0 < strides[j] <= 2048
                or (max(indices) + vertex) * strides[j] + extent > table[ids[j + 1]][1]
            ):
                raise ValueError("invalid vertex stream")
        expected += count * instances
        unique += len(set(indices)) * instances
        records.append(
            struct.pack(
                "<45I", count, instances, vertex & 0xFFFFFFFF, base, width, *fields["pc"], *strides, *ids
            )
        )
    with dest.open("xb") as f:
        f.write(struct.pack("<4I", 0x31564444, len(records), len(table), len(payload)))
        f.writelines(records)
        f.writelines(struct.pack("<2Q", *row) for row in table)
        f.write(payload)
    return dict(
        draws=len(records), frame=frame, elements=expected, uniquePerInstance=unique, buffers=len(table)
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    print(json.dumps(pack(args.root, args.dest)))

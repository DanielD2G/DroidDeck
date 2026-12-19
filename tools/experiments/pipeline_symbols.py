"""Index ARM64 ELF function ranges by GNU build ID."""

from bisect import bisect_right
import json
from pathlib import Path
import re
import struct
import subprocess


def build_id(path):
    with Path(path).open("rb") as f:
        header = f.read(64)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\x00":
            return None
        start = struct.unpack_from("<Q", header, 32)[0]
        step, count = struct.unpack_from("<HH", header, 54)
        for n in range(count):
            f.seek(start + n * step)
            kind, _, off, _, _, size = struct.unpack("<IIQQQQ", f.read(40))
            if kind != 4 or size > 1024 * 1024:
                continue
            f.seek(off)
            notes = f.read(size)
            cursor = 0
            while cursor + 12 <= len(notes):
                namesz, descsz, tag = struct.unpack_from("<III", notes, cursor)
                cursor += 12
                name = notes[cursor : cursor + namesz]
                cursor += (namesz + 3) & ~3
                if tag == 3 and name == b"GNU\0" and 4 <= descsz <= 64 and cursor + descsz <= len(notes):
                    return notes[cursor : cursor + descsz].hex()
                cursor += (descsz + 3) & ~3


def mapped_ids(proc):
    found = {}
    for line in (proc / "maps").read_text().splitlines():
        fields = line.split(None, 5)
        if len(fields) != 6 or "x" not in fields[1] or "/linuxfs/" not in fields[5]:
            continue
        name = fields[5]
        if name in found or ".so" not in Path(name).name:
            continue
        path = Path("/" + name.partition("/linuxfs/")[2])
        try:
            if path.is_file() and path.stat().st_ino == int(fields[4]):
                found[name] = build_id(path)
        except (OSError, struct.error):
            continue
    return {name: key for name, key in found.items() if key}


def index(binary, nm, store):
    key = build_id(binary)
    if not key:
        raise ValueError("need a little-endian AArch64 ELF with a GNU build ID")
    entries = {}
    for mode in ([], ["--dynamic"]):
        lines = subprocess.check_output(
            [nm, *mode, "--defined-only", "--print-size", "--demangle", binary], text=True
        )
        for line in lines.splitlines():
            fields = line.split(None, 3)
            if len(fields) == 4 and fields[2] in ("T", "t", "W", "w") and int(fields[1], 16):
                start = int(fields[0], 16)
                entries.setdefault(start, [start, start + int(fields[1], 16), fields[3]])
        if entries:
            break
    if not entries:
        raise ValueError("no sized function symbols")
    store.mkdir(parents=True, exist_ok=True)
    target = store / (key + ".json")
    if target.exists() and len(json.loads(target.read_bytes())) >= len(entries):
        return target
    target.write_text(json.dumps(sorted(entries.values())))
    return target


class Resolver:
    def __init__(self, store, modules):
        self.maps = {}
        self.modules = modules
        for key in set(modules.values()):
            if not re.fullmatch("[a-f0-9]{8,128}", key):
                raise ValueError("invalid ELF build ID")
            path = store / (key + ".json")
            if path.is_file():
                rows = json.loads(path.read_bytes())
                self.maps[key] = ([a for a, _, _ in rows], rows)

    def lookup(self, name, pc):
        key = self.modules.get(name)
        if key in self.maps:
            starts, rows = self.maps[key]
            i = bisect_right(starts, pc) - 1
            if i >= 0 and pc < rows[i][1]:
                return rows[i][2]

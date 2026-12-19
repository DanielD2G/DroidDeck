"""Pair ARM64X with the installed Proton i386 libraries in a DroidDeck Linux component package."""

from io import BytesIO
import struct
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from zipfile import ZipFile


def pack(folder, mode, i386, version=None):
    version = version or "cae8353-ghost-" + mode + "-dual"
    base = "lib/wine/vkd3d-proton/"
    with ZipFile(folder / f"vkd3d-{mode}.zip") as archive:
        files = {
            "files/" + path: archive.read(path)
            for path in [
                base + "aarch64-windows/" + name
                for name in ("d3d12.dll", "d3d12core.dll")
            ]
        }
        for name in ("d3d12.dll", "d3d12core.dll"):
            data = (i386 / name).read_bytes()
            offset = struct.unpack_from("<I", data, 60)[0]
            if data[:2] != b"MZ" or data[offset : offset + 6] != b"PE\0\0\x4c\x01":
                raise ValueError(f"Expected a 32-bit x86 library: {name}")
            files["files/" + base + "i386-windows/" + name] = data
        license_text = archive.read("LICENSES/vkd3d-proton.txt")
    files["files/" + base + "version"] = (version + "\n").encode()
    profile = {
        "type": "VKD3D-Linux",
        "versionName": version,
        "versionCode": 0,
        "description": "DroidDeck-Proton eeeb222d, ARM64X + stock i386, local experiment "
        + mode,
        "files": [{"source": k, "target": "${proton}/" + k} for k in files],
    }
    items = {
        "profile.json": json.dumps(profile, indent=2).encode(),
        **files,
        "LICENSE": license_text,
    }
    raw = BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for path, data in items.items():
            entry = tarfile.TarInfo("./" + path)
            entry.size = len(data)
            tar.addfile(entry, BytesIO(data))
    compressed = subprocess.check_output(
        ["zstd", "-q", "-9", "-c"], input=raw.getvalue()
    )
    if subprocess.check_output(["zstd", "-dqc"], input=compressed) != raw.getvalue():
        raise ValueError("WCP round trip failed")
    (folder / f"vkd3d-{mode}.wcp").write_bytes(compressed)


if __name__ == "__main__":
    for label in ("control", "candidate"):
        pack(Path(sys.argv[1]), label, Path(sys.argv[2]))

"""Build a local Linux WCP pair using the matching installed WOW64 and Unix libraries."""

import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile


STOCK = "f8be1ece97720c7094916818d8ce308f5abb2aef00c8f0d023b7d94a29b1a058"
ARM64EC = "files/lib/wine/aarch64-windows/libarm64ecfex.dll"


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def pack(stock, stage):
    original = stock.read_bytes()
    if checksum(original) != STOCK:
        raise ValueError("Expected DD-FEXCore-2612+49-nightly at 8d41b19")
    contents = subprocess.check_output(["zstd", "-qdc"], input=original)
    with tarfile.open(fileobj=io.BytesIO(contents)) as archive:
        profile = json.load(archive.extractfile("./profile.json"))
        files = {row["source"]: archive.extractfile("./" + row["source"]).read() for row in profile["files"]}
    for mode in ("base", "afp"):
        dll = (stage / f"{mode}.dll").read_bytes()
        if b"FEX-2612-49-g8d41b19" not in dll or b"compilefault" not in dll:
            raise ValueError(f"Wrong ARM64EC build for {mode}")
        files[ARM64EC] = dll
        profile["versionName"] = f"8d41b19-scalar-{mode}"
        profile["description"] = f"Local ARM64EC {mode} test, matched Linux and WOW64 libraries from 2612+49"
        sums = "".join(f"{checksum(data)}  {path}\n" for path, data in sorted(files.items()))
        payload = {"profile.json": json.dumps(profile).encode(), "SHA256SUMS.txt": sums.encode(), **files}
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as archive:
            for path, data in payload.items():
                info = tarfile.TarInfo("./" + path)
                info.size = len(data)
                info.mode = 0o755 if path in files else 0o644
                archive.addfile(info, io.BytesIO(data))
        out = stage / f"dd-fex-scalar-{mode}-linux.wcp"
        out.write_bytes(subprocess.check_output(["zstd", "-qc", "-8"], input=buf.getvalue()))
        print(checksum(out.read_bytes()), out.name, sep="  ")


if __name__ == "__main__":
    pack(Path(sys.argv[1]), Path(sys.argv[2]))

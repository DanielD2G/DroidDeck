"""Package the whole-batch VKD3D build without changing the Vulkan driver."""

import hashlib
from pathlib import Path
import struct
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from wcp import pack


def code(data):
    (offset,) = struct.unpack_from("<I", data, 60)
    machine, count = struct.unpack_from("<HH", data, offset + 4)
    if (
        data[:2] != b"MZ"
        or data[offset : offset + 4] != b"PE\0\0"
        or machine not in (0xA64E, 0xAA64)
    ):
        raise ValueError("Expected ARM64X DLL")
    (size,) = struct.unpack_from("<H", data, offset + 20)
    for i in range(count):
        name, _, _, length, start = struct.unpack_from(
            "<8sIIII", data, offset + 24 + size + 40 * i
        )
        if name.rstrip(b"\0") == b".text" and length and start + length <= len(data):
            return data[start : start + length]
    raise ValueError("Missing code section")


def package(results, vkd3d, i386, trial="interleave"):
    folder = results / "dist"
    folder.mkdir(exist_ok=True)
    baseline = code((results / "control/d3d12core.dll").read_bytes())
    if code((results / "candidate/d3d12core.dll").read_bytes()) == baseline:
        raise ValueError("Candidate has identical executable code")
    for mode in ("control", "candidate"):
        dlls = {}
        for name in ("d3d12.dll", "d3d12core.dll"):
            data = (results / mode / name).read_bytes()
            code(data)
            dlls["lib/wine/vkd3d-proton/aarch64-windows/" + name] = data
        dlls["LICENSES/vkd3d-proton.txt"] = (vkd3d / "LICENSE").read_bytes()
        with ZipFile(folder / f"vkd3d-{mode}.zip", "x") as archive:
            for name, data in dlls.items():
                archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
        version = "cae8353-turnip-peer-" + mode
        if trial == "adaptive":
            version = "cae8353-turnip-" + ("peer-baseline" if mode == "control" else "adaptive")
        elif trial == "interleave" and mode == "candidate":
            version = "cae8353-turnip-adaptive"
        if trial == "ubwc":
            version = "cae8353-turnip-" + ("peer-candidate" if mode == "control" else "private-ubwc")
        if trial == "scoped":
            version = "cae8353-turnip-" + ("peer-candidate" if mode == "control" else "scoped-barrier")
        pack(folder, mode, i386, version)
        wcp = folder / f"vkd3d-{mode}.wcp"
        print(hashlib.sha256(wcp.read_bytes()).hexdigest(), wcp.name, sep="  ")


if __name__ == "__main__":
    package(*(Path(arg) for arg in sys.argv[1:4]), *sys.argv[4:])

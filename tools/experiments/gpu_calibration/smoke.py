"""Run from a new private guest directory with the probe and its manifest."""

import ctypes as c
import os
from pathlib import Path
from statistics import median
import struct
import sys

root = Path.cwd()
os.environ.update(
    VK_INSTANCE_LAYERS="VK_LAYER_DD_calibration",
    VK_ADD_LAYER_PATH=str(root),
    DD_CALIBRATION_DIR=str(root),
    VK_LOADER_LAYERS_DISABLE="~implicit~",
)
driver = c.CDLL("libvulkan.so.1", mode=c.RTLD_GLOBAL)
probe = c.CDLL(str(root / "probe.so"))
probe.dd_calibration_smoke.argtypes = [c.c_void_p, c.c_uint]
for arg in sys.argv[1:]:
    value = int(arg)
    if not 0 <= value <= 768:
        raise ValueError("out of range")
    (root / "control").write_bytes(struct.pack("<I", value))
    before = set(root.glob("queue-*.csv"))
    rc = probe.dd_calibration_smoke(driver.vkGetInstanceProcAddr, 128)
    if rc:
        raise RuntimeError(f"queue calibration failed at stage {rc}")
    (log,) = set(root.glob("queue-*.csv")) - before
    rows = [line.split(",") for line in log.read_text().splitlines()[1:]]
    if len(rows) != 128 or any(r[0] != "gpu" or int(r[3]) != value for r in rows):
        raise ValueError("invalid query results")
    print(value, median(int(r[4]) for r in rows[32:]) / 1e6, log.name, flush=True)

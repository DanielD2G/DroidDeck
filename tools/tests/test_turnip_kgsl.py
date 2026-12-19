import ctypes
import importlib.util
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"
spec = importlib.util.spec_from_file_location("kgsl_sp", ROOT / "kgsl_sp.py")
kgsl_sp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kgsl_sp)


class KgslTest(unittest.TestCase):
    def setUp(self):
        self.active = []
        self.step = 0

    def ioctl(self, fd, operation, payload):
        self.assertEqual(3, fd)
        self.assertEqual(len(payload), (operation >> 16) & 0x3fff)
        if operation == 0xC020093A:
            self.assertEqual((10, 0, 0, 0), struct.unpack("<I4xQII8x", payload))
            struct.pack_into("<I", payload, 20, 3)
        elif operation == 0xC0140938:
            group, index, lo, hi = struct.unpack("<IIII4x", payload)
            self.assertEqual((10, 0, 0), (group, lo, hi))
            self.active.append(index)
            struct.pack_into("<II", payload, 8, 12, 13)
        elif operation == 0xC018093B:
            ptr, count = struct.unpack("<QI12x", payload)
            self.assertEqual(len(self.active), count)
            records = (ctypes.c_uint64 * (count * 2)).from_address(ptr)
            self.step += 1
            for i, index in enumerate(self.active):
                self.assertEqual((index << 32) | 10, records[i * 2])
                records[i * 2 + 1] = self.step * 100 * index
        elif operation == 0x40100939:
            self.assertEqual((10, self.active.pop()), struct.unpack("<II8x", payload))
        else:
            self.fail(str(operation))

    def test_reads_and_releases(self):
        with patch.object(kgsl_sp.fcntl, "ioctl", self.ioctl), patch.object(kgsl_sp.time, "sleep"):
            self.assertEqual(2, kgsl_sp.sample(3, 0)["readable"])
            self.assertEqual([], self.active)
            self.assertEqual({"busy": 100, "aluWorking": 200, "stallTP": 400},
                             kgsl_sp.sample(3, 1)["globalSP"])
        self.assertEqual([], self.active)

    def test_releases_on_partial_allocation_and_read_errors(self):
        for condition in (lambda op: op == 0xC0140938 and self.active, lambda op: op == 0xC018093B):
            def reject(fd, op, payload):
                if condition(op):
                    raise PermissionError()
                self.ioctl(fd, op, payload)
            with patch.object(kgsl_sp.fcntl, "ioctl", reject), self.assertRaises(PermissionError):
                kgsl_sp.sample(3, 0)
            self.assertEqual([], self.active)

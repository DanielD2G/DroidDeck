import ctypes
import importlib.util
from pathlib import Path
import struct
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"
spec = importlib.util.spec_from_file_location("kgsl_clock", ROOT / "kgsl_clock.py")
clock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clock)


class ClockTest(unittest.TestCase):
    def read(self, ticks, mono, deviation):
        def ioctl(fd, op, req):
            self.assertEqual((7, 0xC0200960, 32), (fd, op, len(req)))
            sources, out, dev, count, pad = struct.unpack("<QQQII", req)
            self.assertEqual((0, 2, 0), (dev, count, pad))
            self.assertEqual([0, 1], list((ctypes.c_uint32 * 2).from_address(sources)))
            stamps = (ctypes.c_uint64 * 2).from_address(out)
            stamps[:] = ticks, mono
            struct.pack_into("<Q", req, 16, deviation)

        with patch.object(clock.time, "CLOCK_BOOTTIME", 7, create=True), \
                patch.object(clock.time, "clock_gettime_ns", side_effect=[1001, 2002]), \
                patch.object(clock.fcntl, "ioctl", ioctl):
            return clock.sample(7)

    def test_calibration(self):
        sample = self.read(19_200_001, 880, 50)
        self.assertEqual(1_000_000_052, sample["gpuNs"])
        self.assertEqual(1501, sample["gpuNs"] + sample["gpuToBootNs"])
        self.assertEqual(554, sample["uncertaintyNs"])
        self.assertEqual(880, sample["monotonicNs"])

    def test_invalid(self):
        for args in ((0, 1, 0), (1, 0, 0), (1, 1, 1002)):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.read(*args)

    def test_unavailable(self):
        with patch.object(clock.os, "open", return_value=7), patch.object(clock.os, "close") as close, \
                patch.object(clock, "sample", side_effect=PermissionError()), self.assertRaises(PermissionError):
            clock.capture()
        close.assert_called_once_with(7)

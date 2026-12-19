from pathlib import Path
import runpy
import struct
import tempfile
import unittest
import zlib


ir3 = runpy.run_path(str(Path(__file__).resolve().parents[1] / "experiments/turnip_ir3.py"))
DRIVER = "ab" * 16
SHADER = "c3" * 32


def database(payload, compressed=None, gpu=b"840"):
    prefix = b"\x01" + DRIVER.encode() + b"\0Turnip Adreno (TM) " + gpu + b"\0\x08" + bytes(8)
    prefix += bytes(-len(prefix) % 4)
    data = zlib.compress(payload) if compressed is None else compressed
    blob = prefix + struct.pack("<III", 0, ~zlib.crc32(data) & 0xffffffff, len(payload)) + data
    header = struct.pack("<8sIQ", b"MESA_DB", 1, 7)
    return header + bytes(32) + struct.pack("<II", ~zlib.crc32(blob) & 0xffffffff, len(blob)) + blob


class TurnipIR3Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "mesa_cache.db"
        info = bytearray(116)
        struct.pack_into("<4I", info, 0, 256, 256, 64, 24)
        struct.pack_into("<2Ibb", info, 36, 1, 2, 16, -1)
        struct.pack_into("<bB", info, 52, 8, 64)
        struct.pack_into("<2I", info, 68, 9, 11)
        self.data = info + SHADER.encode() + b"\0" + bytes(256)

    def test_lookup_returns_only_selected_counters_without_writing(self):
        original = database(self.data)
        self.path.write_bytes(original)
        result = ir3["inspect_cache"]([self.path], [SHADER, "d" * 64])
        self.assertEqual(["d" * 64], result["missing"])
        self.assertEqual({SHADER: {DRIVER: dict(instructions=24, preamble=0, nops=0, loops=0,
                                                privateStores=1, privateLoads=2, fullRegisters=17,
                                                halfRegisters=0, maxWaves=8, subgroupSize=64,
                                                estimatedSsStalls=9, estimatedSyStalls=11)}}, result["shaders"])
        self.assertEqual(original, self.path.read_bytes())

    def test_single_file_foz_cache(self):
        blob = database(self.data)[60:]
        header = struct.pack("<40s4I", b"a" * 40, len(blob), 1,
                             ~zlib.crc32(blob) & 0xffffffff, len(blob))
        db = b"\x81FOSSILIZEDB\x00\x00\x00\x06" + header + blob
        self.path.write_bytes(db)
        result = ir3["inspect_cache"]([self.path], [SHADER])
        self.assertEqual(17, result["shaders"][SHADER][DRIVER]["fullRegisters"])
        for damaged in (db[:38], db[:-1], db[:-1] + b"x", db[:60] + b"\x02" + db[61:]):
            self.path.write_bytes(damaged)
            with self.assertRaises(ValueError):
                ir3["inspect_cache"]([self.path], [SHADER])

    def test_skip_other_devices(self):
        self.path.write_bytes(database(self.data, gpu=b"740"))
        result = ir3["inspect_cache"]([self.path], [SHADER])
        self.assertEqual(0, result["decoded"])
        self.assertEqual([SHADER], result["missing"])

    def test_reject_corruption_or_wrong_layout(self):
        original = database(self.data)
        for invalid in (original[:-1], original[:-1] + bytes([original[-1] ^ 1]),
                        database(bytes(116) + SHADER.encode() + b"\0"),
                        database(SHADER.encode() + b"\0")):
            self.path.write_bytes(invalid)
            with self.assertRaises(ValueError):
                ir3["inspect_cache"]([self.path], [SHADER])

    def test_reject_abbreviated_hashes(self):
        with self.assertRaises(ValueError):
            ir3["inspect_cache"]([], [SHADER[:12]])

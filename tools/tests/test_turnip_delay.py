import hashlib
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/delay"
spec = importlib.util.spec_from_file_location("delays", ROOT / "delays.py")
delays = importlib.util.module_from_spec(spec)
spec.loader.exec_module(delays)


def output(errors=0):
    return "\n".join(
        [f"groups={n} errors={errors if n == 1 else 0}" for n in delays.GROUPS]
        + [f"checked=125440 errors={errors}"]
    )


class DelayTests(unittest.TestCase):
    def test_errors_are_data_only_for_experimental_variants(self):
        self.assertEqual(delays.totals(output(16), 1, False)[1], 16)
        for text, status, control in [
            (output(16), 0, False),
            (output(16), 1, True),
            (output(), 1, True),
            (output().replace("groups=2 ", "groups=1 "), 0, True),
            (output().replace("checked=125440", "checked=64"), 0, True),
            (output(16).replace("groups=1 errors=16", "groups=1 errors=0"), 1, False),
        ]:
            with self.subTest(text=text, status=status, control=control):
                with self.assertRaises(ValueError):
                    delays.totals(text, status, control)

    def test_loader_must_confirm_override(self):
        h = delays.TESTS["raw"][0]
        header = f"MESA: info: Native code for unnamed CL shader  with blake3 {h}:"
        text = f"{header}\nMESA: info: @in(r0.x)\nMESA: info: end\n"
        self.assertEqual(delays.extract(text, "raw", False), ["end"])
        for log, shader, override in [(text, "raw", True), (text, "fp", False), (text * 2, "raw", False)]:
            with self.assertRaises(ValueError):
                delays.extract(log, shader, override)

    def test_only_change_data_dependencies(self):
        ops = ["(nop3) arithmetic"] * 8
        lines = ["(nop3) address", "load", *ops, "(rpt2)nop", "store", "end"]
        digest = hashlib.sha256(delays.assembly(lines).encode()).hexdigest()
        with patch.dict(delays.TESTS, {"raw": ("", digest)}):
            variants = delays.variants("raw", lines)
            with self.assertRaises(ValueError):
                delays.variants("raw", lines[1:])
        self.assertEqual(variants["control"], lines)
        self.assertEqual(variants["alu"][2:9], ["(nop2) arithmetic"] * 7)
        self.assertEqual(variants["alu"][9:], lines[9:])
        for mode, body in variants.items():
            self.assertEqual(body[:2], lines[:2])
            self.assertEqual(body[-2:], lines[-2:])
            if mode != "alu":
                self.assertEqual(body[:9], lines[:9])
        self.assertEqual(variants["store"][9:-2], ["(nop2) arithmetic", "(rpt2)nop"])
        self.assertEqual(variants["wait4"][9:-2], ["(nop3) arithmetic", "nop"])
        self.assertEqual(variants["wait0"][9:-2], ["arithmetic"])

    def test_reciprocal_never_shortens_store(self):
        lines = ["load", "(nop3) add", "(rpt2)nop", "rcp", "(ss)nop", "store", "end"]
        digest = hashlib.sha256(delays.assembly(lines).encode()).hexdigest()
        with patch.dict(delays.TESTS, {"reciprocal": ("", digest)}):
            variants = delays.variants("reciprocal", lines)
        self.assertEqual(set(variants), {"original", "control", "gap5", "gap4", "gap3", "gap2"})
        self.assertEqual(variants["gap5"][1:3], ["(nop3) add", "(rpt1)nop"])
        for body in variants.values():
            self.assertEqual(body[-4:], lines[-4:])


if __name__ == "__main__":
    unittest.main()

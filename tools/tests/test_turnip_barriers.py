import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/barriers"
spec = importlib.util.spec_from_file_location("barrier_timings", ROOT / "timings.py")
timings = importlib.util.module_from_spec(spec)
spec.loader.exec_module(timings)


def sample():
    rows = ["device=Turnip vendor=5143 id=44050a31"]
    for groups in (1, 32, 512, 4096):
        for i in range(160):
            start = len(rows) * 10000
            mode = (i % 4) in (1, 2)
            duration = 9000 if i < 32 else 5000 - 255 * mode
            rows.append(f"{groups} {i} {int(mode)} {start} {start + 9999} {duration}")
    return "\n".join([*rows, "checked=2376192 errors=0"])


class BarrierTest(unittest.TestCase):
    def test_match_complete_pairs_only(self):
        rows = [
            dict(start=330000, end=335000, khz=902000),
            dict(start=335000, end=350000, khz=902000),
            dict(start=350000, end=351000, khz=500000),
            dict(start=351000, end=390000, khz=902000),
        ]
        ranges = timings.frequency_ranges(rows, 902000)
        self.assertEqual(ranges, [(330000, 350000), (351000, 390000)])
        result = timings.summarize(sample(), ranges)
        self.assertEqual([r["pairs"] for r in result], [2, 0, 0, 0])
        self.assertEqual(result[0]["saved_ns"], 1)
        self.assertIsNone(result[1]["saved_ns"])
        for invalid in [rows[::-1], rows[:1] + rows[2:], [dict(start=3, end=2, khz=1)]]:
            with self.assertRaises(ValueError):
                timings.frequency_ranges(invalid, 902000)

    def test_paired_after_warmup(self):
        data = timings.summarize(sample())
        self.assertEqual([r["groups"] for r in data], [1, 32, 512, 4096])
        for r in data:
            self.assertEqual(r["global_us"], 5)
            self.assertEqual(r["buffer_us"], 4.745)
            self.assertEqual(r["saved_ns"], 1)
            self.assertEqual(r["wins"], 64)
            self.assertEqual(r["pairs"], 64)

    def test_refuse_invalid(self):
        for old, new in [
            ("id=44050a31", "id=1"),
            ("errors=0", "errors=1"),
            ("checked=2376192", "checked=0"),
            ("1 0 0 ", "1 0 1 "),
            ("1 1 1 ", "1 1 0 "),
            (" 20000 ", " 10000 "),
            (" 9000\n", " 15000\n"),
            (" 9000\n", " 0\n"),
        ]:
            with self.subTest(old=old), self.assertRaises(ValueError):
                timings.summarize(sample().replace(old, new, 1))
        with self.assertRaises(ValueError):
            timings.summarize("\n".join(sample().splitlines()[1:]))

    def test_native_envelope(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "file.json")
            result = dict(
                ok=True, timedOut=False, exitCode=0, stdout=dict(text=sample())
            )
            path.write_text(json.dumps(result))
            self.assertEqual(timings.output(path), sample())
            for override in [
                dict(ok=False),
                dict(timedOut=True),
                dict(exitCode=1),
                dict(stdout=dict(text=sample(), truncated=True)),
            ]:
                path.write_text(json.dumps({**result, **override}))
                with self.assertRaises(ValueError):
                    timings.output(path)

    @unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
    def test_cche_flush_mask(self):
        path = ROOT / "cche.patch"
        changes = "\n".join(
            line[1:]
            for line in path.read_text().splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        program = (
            r"""
        #include <assert.h>
        enum { A6XX=6, A7XX=7, A8XX=8, TU_CMD_FLAG_WAIT_MEM_WRITES=1,
               TU_CMD_FLAG_WAIT_FOR_ME=2, TU_CMD_FLAG_WAIT_FOR_IDLE=4 };
        static unsigned fold(int CHIP, bool emit_subpass_slice_fence, unsigned flushes) {
        """
            + changes
            + r"""
            return flushes;
        }
        int main() {
            for (int gen=6; gen<=9; ++gen) {
                for (int fence=0; fence<=1; ++fence) {
                    for (unsigned mask=0; mask<1024; ++mask) {
                        const unsigned expected = gen==8 && !fence && (mask & 7)==4 ? mask-4 : mask;
                        assert(fold(gen, fence, mask)==expected);
                    }
                }
            }
        }
        """
        )
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "guard")
            subprocess.run(
                [
                    "c++",
                    "-Wall",
                    "-Wextra",
                    "-std=c++17",
                    "-Werror",
                    "-x",
                    "c++",
                    "-",
                    "-o",
                    p,
                ],
                input=program,
                text=True,
                check=True,
            )
            subprocess.run([p], check=True)

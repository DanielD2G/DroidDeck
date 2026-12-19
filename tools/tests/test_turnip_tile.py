import itertools
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"
coverage = runpy.run_path(str(ROOT / "tile_coverage.py"))


class TurnipTileTest(unittest.TestCase):
    def test_coverage_counts_only_direct_eligible_work(self):
        inputs = [
            dict(id="mixed", groups=[4, 4, 1], local=[16, 4, 1], ns=5000000, calls=2, unaligned=False),
            dict(id="mixed", groups=[1, 1, 1], local=[16, 4, 1], ns=1000000, calls=2, unaligned=False),
            dict(id="a", groups=[4, 4, 1], local=[8, 8, 1], ns=2000000, calls=1, unaligned=True),
            dict(id="b", groups=[16, 16, 1], local=[8, 8, 1], ns=3000000, calls=4, unaligned=False),
        ]
        profile = dict(frames=2, directDispatches=inputs, workloads=dict(computeShaders=[
            dict(event="compute", ns=11000000), dict(event="compute_indirect", ns=12000000)]))
        report = coverage["report"](profile)
        self.assertEqual(4, report["eligibleMs"])
        self.assertEqual(1.5, report["otherDirectMs"])
        self.assertEqual(0.5, report["singleGroupMs"])
        self.assertEqual([2500, 750], [s["usPerCall"] for s in report["eligibleShaders"]])
        inputs.pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            coverage["report"](profile)

    @unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
    def test_driver_policy_matches_trace_filter(self):
        patch = (ROOT / "turnip-tile.patch").read_text()
        code = "\n".join(s[1:] for s in patch.splitlines() if s.startswith("+") and not s.startswith("+++"))
        code = code[:code.index("\n}") + 2]
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "tile"
            src = """#include <cstdint>
#include <cstdio>
""" + code + """
int main() {
    uint16_t local[3];
    uint32_t groups[3];
    if (tu_cs_tiled_plane(nullptr, nullptr)) return 1;
    while (scanf("%hu %hu %hu %u %u %u", local, local+1, local+2, groups, groups+1, groups+2) == 6)
        puts(tu_cs_tiled_plane(local, groups) ? "1" : "0");
}
"""
            subprocess.run(["c++", "-std=c++17", "-Werror", "-x", "c++", "-o", str(exe), "-"],
                           input=src, text=True, check=True)
            sizes = (1, 2, 4, 6, 8, 12, 16, 32)
            cases = list(itertools.product(sizes, sizes, (1, 2), (1, 3, 4, 120), (3, 4, 135), (1, 2)))
            lines = "".join(" ".join(map(str, args)) + "\n" for args in cases)
            result = subprocess.run([str(exe)], input=lines, text=True, capture_output=True, check=True)
            expected = [coverage["tiled_plane"](dict(local=c[:3], groups=c[3:], unaligned=False))
                        for c in cases]
            self.assertEqual(expected, [line == "1" for line in result.stdout.splitlines()])

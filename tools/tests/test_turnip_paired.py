from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"


class PairedTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
    def test_compiled_selector(self):
        patch = (ROOT / "turnip-paired.patch").read_text()
        added = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+"))
        policy = added[added.index("struct paired_algo"):added.index("} paired;")] + "};"
        program = """
#include <algorithm>
#include <array>
#include <atomic>
#include <cassert>
#include <cstdint>
""" + policy + """
int main() {
    for (unsigned cost : {80u, 94u, 95u, 100u, 300u}) {
        paired_algo policy;
        unsigned timed = 0, sys = 0;
        for (unsigned i = 0; i < 16 + 32 * 8; ++i) {
            auto choice = policy.choose();
            if (i < 16) assert(choice.measure);
            if (choice.measure) {
                ++timed;
                sys += choice.sysmem;
                policy.update(choice.sysmem, i == 5 ? 50000 : choice.sysmem ? 100 : cost);
            } else {
                assert(choice.sysmem == (cost >= 95));
            }
        }
        assert(timed == 32 && sys == 16);
        for (unsigned i = 0; i < 7; ++i) policy.update(false, 50);
        assert(!policy.choose().sysmem);
        for (unsigned i = 0; i < 7; ++i) policy.update(false, 500);
        assert(policy.choose().sysmem);
    }
    paired_algo missing;
    for (unsigned i = 0; i < 16; ++i) {
        auto decision = missing.choose();
        missing.update(decision.sysmem, decision.sysmem ? 50 : 0);
    }
    assert(missing.choose().sysmem);
}
"""
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "paired"
            subprocess.run(["c++", "-std=c++17", "-Wall", "-Werror", "-x", "c++", "-", "-o", exe],
                           input=program, text=True, check=True)
            subprocess.run([exe], check=True)

    def test_cost_by_mode_and_threshold(self):
        report = runpy.run_path(str(ROOT / "paired_cost.py"))["report"]
        profile = dict(first=1, last=2, frames=2)
        start = "1,2,100,start_render_pass,width=8, height=4, clearCPP=4, loadCPP=8, storeCPP=12, ubwc=y|y"
        small = "1,2,1100,end_render_pass,drawCount=31, tiledRender=false"
        large = "1,2,3100,end_render_pass,drawCount=32, tiledRender=true"
        rows = report([start, small, start, large], profile)
        self.assertEqual([True, False], [row["large"] for row in rows])
        self.assertEqual(0.0015, rows[0]["msPerFrame"])
        self.assertEqual(3, rows[0]["gmem"]["medianUs"])
        self.assertEqual(31, rows[1]["sysmem"]["medianDraws"])
        for incomplete in ([start], [large], [start, start], [start, large.replace("1,2,", "1,3,")]):
            with self.assertRaises(ValueError):
                report(incomplete, profile)

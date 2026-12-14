from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest


PATCH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/gamescope-slow-direct.patch"


class SlowDirectTests(unittest.TestCase):
    def test_startup_and_runtime_share_the_mode(self):
        patch = PATCH.read_text()
        init = patch.split("bool CWaylandBackend::Init()")[1]
        self.assertLess(init.index("cv_wayland_slow_direct.RunCallback()"), init.index("g_nOutputWidth"))
        self.assertIn('cv_wayland_slow_direct( "wayland_slow_direct", 0,', patch)
        self.assertIn("s_slowDirectMode.store( int( var )", patch)
        self.assertIn("const int mode = s_slowDirectMode.load(", patch)

    def test_only_changes_the_early_release_fallback(self):
        patch = PATCH.read_text()
        removed = [s for s in patch.splitlines() if s.startswith("- ") and not s[1:].strip().startswith("//")]
        self.assertEqual(removed, ["-            bNeedsFullComposite |= m_pBackend->HostReleasesBeforeScanout();"])
        self.assertIn("bNeedsFullComposite |= early && !forward;", patch)
        self.assertIn("fb && fb->ShowsClientBuffer() && fb->GetHostBuffer()", patch)
        self.assertIn("native && !bNeedsFullComposite", patch)
        self.assertIn("early && eligible", patch)
        self.assertIn("&& mode == 2", patch)
        self.assertNotIn("OnCompositorRelease", patch)
        self.assertNotIn("OnScanoutDone", patch)

    def test_cadence(self):
        compiler = shutil.which(os.environ.get("CXX", "c++"))
        if not compiler:
            self.skipTest("C++ compiler required")
        header = PATCH.read_text().split("+++ b/src/slow_direct.hpp\n")[1].split("diff --git")[0]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            code = "".join(line[1:] for line in header.splitlines(True) if line.startswith("+"))
            (path / "slow_direct.hpp").write_text(code)
            (path / "test.cpp").write_text(PROGRAM)
            subprocess.run(
                [compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", "test.cpp", "-o", "run"],
                cwd=path,
                check=True,
            )
            subprocess.run([path / "run"], check=True, cwd=path)


PROGRAM = r"""
#include "slow_direct.hpp"
#include <cassert>

int main()
{
    gamescope::SlowDirect policy;
    uint64_t now = 1;
    auto block = [&](uint64_t interval, int hz, bool previous, bool expected)
    {
        for (int i = 0; i < 8; ++i)
            assert(policy.Update(true, hz, now += interval) == (i == 7 ? expected : previous));
    };
    assert(!policy.Update(true, 120000, now));
    block(8333333, 120000, false, false);
    assert(!policy.Update(true, 120000, now += 123000000));
    for (int i = 0; i < 7; ++i)
        assert(!policy.Update(true, 120000, now += 8333333));
    block(35500000, 120000, false, true);
    block(15000000, 120000, true, true);
    block(12500000, 120000, true, false);
    block(35500000, 120000, false, true);
    assert(!policy.Update(true, 90000, now += 35500000));
    block(35500000, 90000, false, true);
    assert(!policy.Update(false, 90000, now += 35500000));
    assert(!policy.Update(true, 90000, now += 35500000));
    block(35500000, 90000, false, true);
    assert(!policy.Update(true, 90000, now += 200000000));
    block(35500000, 90000, false, true);
    assert(!policy.Update(true, 90000, now));
    assert(!policy.Update(true, 0, now += 35500000));
    assert(!policy.Update(true, -1, now += 35500000));
    assert(!policy.Update(true, 60000, now += 35500000));
    block(16666667, 60000, false, false);
    block(35500000, 60000, false, true);
}
"""

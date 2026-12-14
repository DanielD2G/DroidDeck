"""Record the two Adreno submission paths without an Android GPU."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from test_vk_pending_completion import function

SOURCE = Path(__file__).resolve().parents[2] / 'app/src/main/cpp/waylandcomp/src/snapdragon_fg.cpp'


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('c++'), 'requires a Linux C++ compiler')
class SnapdragonOutputTest(unittest.TestCase):
    def test_storage_import_fallback_and_foreign_ownership(self):
        if not Path('/usr/include/vulkan/vulkan.h').exists():
            self.skipTest('requires Vulkan headers')
        src = SOURCE.read_text()
        harness = Path(__file__).with_name('snapdragon_output.cpp').read_text()
        code = '\n'.join(function(src, name) for name in ('acquire', 'descriptor', 'run'))
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'output'
            subprocess.run(['c++', '-x', 'c++', '-std=c++20', '-O2', '-Wall', '-Werror',
                            '-o', str(exe), '-'], input=harness.replace('// ENGINE', code),
                           text=True, check=True)
            subprocess.run([exe], check=True)

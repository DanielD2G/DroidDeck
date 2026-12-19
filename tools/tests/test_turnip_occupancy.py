from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"


def additions(file):
    patch = (ROOT / "ir3-occupancy.patch").read_text()
    section = patch.split("+++ b/src/freedreno/" + file + "\n", 1)[1].split("--- a/", 1)[0]
    return "\n".join(line[1:] for line in section.splitlines() if line.startswith("+"))


@unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
class OccupancyTest(unittest.TestCase):
    def test_pair_mode(self):
        guard = additions("vulkan/tu_shader.cc").split(".wave_pair_mode =", 1)[0]
        offset = additions("ir3/ir3_nir_lower_io_offsets.c")
        program = (
            """
            #include <cassert>
            enum { A8XX = 8 };
            struct Device {
                struct { bool has_fs_wave_pair_mode; unsigned reg_size_vec4; } props;
                unsigned wave_granularity;
            };
            struct Physical { Device *info; };
            struct Logical { Physical *physical_device; };
            struct Stream { Logical *device; };
            struct Shader {
                struct { int max_reg, max_half_reg; bool double_threadsize; int max_waves; } info;
            };
            bool enabled(int CHIP, Stream *cs, Shader *fs) {
            """
            + guard
            + """
                return pair_mode;
            }
            bool eligible(unsigned y, unsigned stride) {
                struct Info { unsigned workgroup_size[3]; } data{{1, y, 1}};
                Info *info = &data;
            """
            + offset[offset.index("   if (info->workgroup_size") :]
            + """
                return stride > 1 && (stride & (stride - 1));
            }
            int main() {
                for (int gen : {7, 8, 9})
                for (bool feature : {false, true})
                for (unsigned size : {96u, 128u})
                for (int full = 0; full <= 64; ++full)
                for (int half = 0; half <= 8; ++half)
                for (bool wide : {false, true})
                for (int cap = 2; cap <= 32; cap += 2) {
                    Device device{{feature, size},2};
                    Physical physical{&device};
                    Logical logical{&physical};
                    Stream cs{&logical};
                    Shader fs{{full-1, half-1, wide, cap}};
                    int cost = (2*full + half + 1)/2 * (1 + int(wide));
                    int pairs = cost ? int(size)/cost : 0;
                    int grouped = pairs < 2 ? pairs : (pairs / 2) * 2;
                    bool gain = pairs > grouped && cap > 2*grouped;
                    assert(enabled(gen, &cs, &fs) == (feature && !(gen == 8 && gain)));
                }
                for (unsigned y : {1u, 2u, 4u})
                for (unsigned i = 0; i <= 256; ++i)
                    assert(eligible(y, i) == ((y > 1 || i >= 64) && __builtin_popcount(i) > 1));
            }
            """
        )
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory, "dispatch")
            subprocess.run(
                ["c++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-x", "c++", "-", "-o", str(exe)],
                input="#include <initializer_list>\n" + program,
                text=True,
                check=True,
            )
            subprocess.run([exe], check=True)

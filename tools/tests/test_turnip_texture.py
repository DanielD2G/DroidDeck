from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"


def selector():
    patch = (ROOT / "ir3-texture.patch").read_text()
    source = "\n".join(line[1:] for line in patch.splitlines() if line.startswith("+"))
    start = source.index("static bool\ntry_texture_schedule(")
    end = source.index("\n}", source.index("prefer_texture_schedule(", start))
    return source[start:end + 2]


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class TextureScheduleTest(unittest.TestCase):
    def test_selector_rejects_pressure_stalls_and_spills(self):
        code = """
        #include <assert.h>
        #include <stdbool.h>
        #define DIV_ROUND_UP(a, b) (((a)+(b)-1)/(b))
        struct ir3_info {
            unsigned loops, stp_count, ldp_count, instrs_per_cat[7], sy, systall;
            unsigned instrs_count, nops_count, sstall, ss, max_waves, max_reg;
            unsigned max_half_reg, subgroup_size, double_threadsize;
            unsigned constlen, size, preamble_instrs_count;
        };
        struct ir3_shader_variant { struct ir3_info info; unsigned pvtmem_size; };
        """ + selector() + """
        int main(void) {
            struct ir3_shader_variant base = {.info = {
                .instrs_per_cat = {[5]=12}, .sy=3, .systall=96,
                .instrs_count=384, .max_waves=8, .subgroup_size=64,
            }};
            assert(try_texture_schedule(&base.info));
            #define SKIP(field,value) do { struct ir3_info bad=base.info; \\
                bad.field=value; assert(!try_texture_schedule(&bad)); } while (0)
            SKIP(loops,1); SKIP(stp_count,1); SKIP(ldp_count,1);
            SKIP(instrs_per_cat[6],1); SKIP(instrs_per_cat[5],11);
            SKIP(sy,4); SKIP(sy,0); SKIP(systall,95); SKIP(instrs_count,385);
            struct ir3_shader_variant alt=base;
            assert(!prefer_texture_schedule(&base,&alt));
            alt.info.systall--;
            assert(prefer_texture_schedule(&base,&alt));
            #define REJECT(field) do { struct ir3_shader_variant bad=alt; \\
                bad.field++; assert(!prefer_texture_schedule(&base,&bad)); } while (0)
            REJECT(info.instrs_count); REJECT(info.nops_count); REJECT(info.sstall);
            REJECT(info.sy); REJECT(info.ss); REJECT(info.max_reg); REJECT(info.max_half_reg);
            REJECT(info.subgroup_size); REJECT(info.double_threadsize);
            REJECT(info.ldp_count); REJECT(info.stp_count); REJECT(pvtmem_size);
            REJECT(info.constlen); REJECT(info.size); REJECT(info.preamble_instrs_count);
            alt.info.max_waves--;
            assert(!prefer_texture_schedule(&base,&alt));
        }
        """
        with tempfile.TemporaryDirectory() as work:
            exe = Path(work) / "test"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                           check=True, input=code, text=True)
            subprocess.run([exe], check=True)


class TextureWorkloadTest(unittest.TestCase):
    def test_dependent_texture_inputs_match_cpu_reference(self):
        for mode, taps in ((262, 30), (332, 37)):
            with self.subTest(mode=mode):
                source = (ROOT / "texture" / f"dep-{mode}-{taps}.frag").read_text()
                actual = [line.strip() for line in source.splitlines() if "+=" in line]
                expected = []
                for i in range(taps):
                    if i and i % (6 + mode % 7) == 0:
                        expected.append("xy += vec2(v.xy&uvec2(127));")
                    seed = (i * 2654435769 + mode * 26699) & 0xffffffff
                    offset = (((seed ^ (seed >> 13)) * 0x85ebca6b) & 0xffffffff) >> 18
                    x, y = offset & 127, offset >> 7
                    op = f".xyxy ^ {313 * i}u" if mode == 262 else f" * {2 * i + 11}u"
                    expected.append(
                        f"v += (textureLod(data, (xy+vec2({x}.0,{y}.0))/128.0, 0.0){op});"
                    )
                self.assertEqual(expected, actual)

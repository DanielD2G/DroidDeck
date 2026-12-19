from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PATCH = (
    Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/ir3-select.patch"
)


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class TurnipSelectTest(unittest.TestCase):
    def test_compiled_selection_policy(self):
        source = "\n".join(
            line[1:]
            for line in PATCH.read_text().splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        start = source.index("static bool\ntry_selects(")
        end = source.index("\n}", source.index("prefer_selects(", start)) + 2
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "select"
            subprocess.run(
                [
                    "cc",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-x",
                    "c",
                    "-",
                    "-o",
                    exe,
                ],
                input=PRELUDE + source[start:end] + CHECKS,
                text=True,
                check=True,
            )
            subprocess.run([exe], check=True)


PRELUDE = """
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
enum { MESA_SHADER_COMPUTE = 5 };
static const char *ir3_shader_override_path;
struct ir3_info {
    unsigned instrs_count, nops_count, instrs_per_cat[7], stp_count, ldp_count;
    unsigned subgroup_size, max_waves, sstall, systall;
};
struct ir3_shader_variant {
    struct ir3_info info;
    struct compiler { unsigned gen; } *compiler;
    struct shader { struct nir { struct { bool internal; } info; } *nir; } *shader;
    unsigned type, local_size[3];
    bool local_size_variable;
};
"""


CHECKS = """
int main(void) {
    struct ir3_shader_variant v = {
        .info = { .instrs_count=1000, .nops_count=250, .instrs_per_cat={266,0,0,0,0,10,20},
                  .subgroup_size=64, .max_waves=10, .sstall=40, .systall=90 },
        .compiler=&(struct compiler){8},
        .shader=&(struct shader){&(struct nir){0}},
        .type=MESA_SHADER_COMPUTE, .local_size={16,16,1}
    };
    assert(try_selects(&v));
    #define EXCLUDE(field, value) do { struct ir3_shader_variant u=v; u.field=value; assert(!try_selects(&u)); } while(0)
    EXCLUDE(type, 0);
    EXCLUDE(compiler, &(struct compiler){7});
    EXCLUDE(shader, &(struct shader){&(struct nir){.info.internal=true}});
    EXCLUDE(local_size[1], 1);
    EXCLUDE(local_size_variable, true);
    EXCLUDE(info.instrs_count, 767);
    EXCLUDE(info.nops_count, 249);
    EXCLUDE(info.instrs_per_cat[0], 265);
    EXCLUDE(info.stp_count, 1);
    EXCLUDE(info.ldp_count, 1);
    ir3_shader_override_path="test";
    assert(!try_selects(&v));
    struct ir3_info alt=v.info;
    alt.instrs_count=970;
    assert(prefer_selects(&v.info, &alt));
    #define REJECT(field, value) do { struct ir3_info a=alt; a.field=value; assert(!prefer_selects(&v.info, &a)); } while(0)
    REJECT(instrs_count, 971);
    REJECT(subgroup_size, 32);
    REJECT(max_waves, 8);
    REJECT(stp_count, 1);
    REJECT(ldp_count, 1);
    REJECT(instrs_per_cat[5], 11);
    REJECT(instrs_per_cat[6], 21);
    REJECT(sstall, 41);
    REJECT(systall, 91);
    REJECT(nops_count, 251);
}
"""

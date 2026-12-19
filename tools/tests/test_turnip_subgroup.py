from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PATCH = (
    Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/ir3-subgroup.patch"
)


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class TurnipSubgroupTest(unittest.TestCase):
    def test_compiled_selection_policy(self):
        source = "\n".join(
            line[1:]
            for line in PATCH.read_text().splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        start = source.index("static bool\ntry_uniform_reads(")
        end = source.index("\n}", source.index("prefer_uniform_reads(", start)) + 2
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "subgroup"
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
    unsigned type;
    bool local_size_variable;
};
"""


CHECKS = """
int main(void) {
    struct ir3_shader_variant v = {
        .info = { .instrs_count=2000, .instrs_per_cat={0,0,0,0,0,16,20},
                  .subgroup_size=64, .max_waves=10, .sstall=40, .systall=90 },
        .compiler=&(struct compiler){8},
        .shader=&(struct shader){&(struct nir){0}},
        .type=MESA_SHADER_COMPUTE
    };
    assert(try_uniform_reads(&v));
    #define EXCLUDE(field, value) do { struct ir3_shader_variant u=v; u.field=value; assert(!try_uniform_reads(&u)); } while(0)
    EXCLUDE(type, 0);
    EXCLUDE(compiler, &(struct compiler){7});
    EXCLUDE(shader, &(struct shader){&(struct nir){.info.internal=true}});
    EXCLUDE(info.instrs_count, 1023);
    EXCLUDE(info.instrs_per_cat[5], 15);
    EXCLUDE(info.max_waves, 0);
    EXCLUDE(info.max_waves, 17);
    EXCLUDE(info.stp_count, 1);
    EXCLUDE(info.ldp_count, 1);
    ir3_shader_override_path="test";
    assert(!try_uniform_reads(&v));
    struct ir3_info alt=v.info;
    alt.max_waves=12;
    alt.instrs_count=2060;
    assert(prefer_uniform_reads(&v.info, &alt));
    #define REJECT(field, value) do { struct ir3_info a=alt; a.field=value; assert(!prefer_uniform_reads(&v.info, &a)); } while(0)
    REJECT(instrs_count, 2061);
    REJECT(subgroup_size, 32);
    REJECT(max_waves, 11);
    REJECT(stp_count, 1);
    REJECT(ldp_count, 1);
    REJECT(instrs_per_cat[5], 17);
    REJECT(instrs_per_cat[6], 21);
    REJECT(sstall, 41);
    REJECT(systall, 91);

}
"""


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class TurnipUniformReadTest(unittest.TestCase):
    def test_compiled_read_filter(self):
        source = "\n".join(
            line[1:] for line in PATCH.read_text().splitlines() if line.startswith("+")
        )
        start = source.index("static nir_intrinsic_instr *\nuniform_buffer_read")
        end = source.index("\n}", start) + 2
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "filter"
            subprocess.run(
                ["cc", "-std=c11", "-Werror", "-Wall", "-Wextra", "-x", "c", "-", "-o", exe],
                input=NIR + source[start:end] + FILTER,
                text=True,
                check=True,
            )
            subprocess.run([exe], check=True)


NIR = """
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
enum { nir_instr_type_intrinsic = 1, nir_intrinsic_load_ssbo };
enum {
    ACCESS_NON_WRITEABLE = 1, ACCESS_CAN_REORDER = 2, ACCESS_NON_UNIFORM = 4,
    ACCESS_COHERENT = 8, ACCESS_VOLATILE = 16, ACCESS_ATOMIC = 32
};
typedef struct { bool divergent; unsigned num_components, bit_size; } nir_def;
typedef struct { unsigned type; } nir_instr;
typedef struct {
    nir_instr instr;
    unsigned intrinsic, access;
    nir_def def;
    struct { nir_def *ssa; } src[2];
} nir_intrinsic_instr;
#define nir_instr_as_intrinsic(i) ((nir_intrinsic_instr *)(i))
#define nir_intrinsic_access(i) ((i)->access)
"""


FILTER = """
int main(void) {
    nir_def desc={0}, offset={0};
    nir_intrinsic_instr v = {
        .instr = {nir_instr_type_intrinsic}, .intrinsic=nir_intrinsic_load_ssbo,
        .def={false, 1, 32}, .src={{&desc},{&offset}}
    };
    for (unsigned access=0;access<64;access++) {
        v.access=access;
        for (unsigned div=0;div<8;div++) {
            v.def.divergent=div&1;
            desc.divergent=div&2;
            offset.divergent=div&4;
            for (unsigned width=1;width<=8;width++) {
                v.def.num_components=width;
                for (unsigned bits=8;bits<=64;bits*=2) {
                    v.def.bit_size=bits;
                    bool expected=access==3 && !div && width<=4 && bits==32;
                    assert((uniform_buffer_read(&v.instr)!=NULL)==expected);
                }
            }
        }
    }
    v.access=3;
    v.def=(nir_def){false,1,32};
    desc.divergent=offset.divergent=false;
    v.intrinsic=0;
    assert(!uniform_buffer_read(&v.instr));
    nir_instr other={0};
    assert(!uniform_buffer_read(&other));
}
"""

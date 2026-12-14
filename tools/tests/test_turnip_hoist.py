from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

PATCH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/ir3-hoist.patch"


class HoistTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "requires C compiler")
    def test_shared_descriptor_proof(self):
        lines = PATCH.read_text().splitlines()
        code = "\n".join(line[1:] for line in lines if line.startswith("+"))
        policy = code[code.index("static bool\nir3_hoist_bound_ssbo"):code.index("\n}") + 2]
        source = """
#include <stdbool.h>
#include <assert.h>
#include <stddef.h>
enum {
    nir_instr_type_intrinsic = 1, nir_intrinsic_load_ssbo = 2,
    ACCESS_NON_WRITEABLE = 1, ACCESS_CAN_REORDER = 2, ACCESS_NON_UNIFORM = 4,
    ACCESS_VOLATILE = 8, ACCESS_COHERENT = 16,
};
typedef struct { int cf_node; } nir_block;
typedef struct { nir_block *block; int type; } nir_instr;
typedef struct source source;
typedef struct { int bit_size, num_components; source *users[4]; bool bindless; } nir_def;
struct source { nir_def *ssa; nir_instr *parent; bool is_if; };
typedef struct { nir_instr instr; unsigned intrinsic, access; nir_def def; source src[2]; } nir_intrinsic_instr;
static nir_block first, branch;
#define nir_instr_as_intrinsic(i) ((nir_intrinsic_instr *)(i))
#define nir_intrinsic_access(i) ((i)->access)
#define ir3_bindless_resource(s) ((s).ssa->bindless)
#define nir_start_block(f) (&first)
#define nir_foreach_use_including_if(use, d) \\
    for (source **p = (d)->users, *use = *p; use; use = *++p)
#define nir_src_is_if(s) ((s)->is_if)
#define nir_src_use_instr(s) ((s)->parent)
""" + policy + """
int main(void) {
    nir_def desc = {.bindless = true}, unrelated = {.bindless = true};
    nir_intrinsic_instr op = {
        .instr = {&branch, nir_instr_type_intrinsic},
        .intrinsic = nir_intrinsic_load_ssbo,
        .def = {.bit_size = 32, .num_components = 1},
        .access = ACCESS_CAN_REORDER | ACCESS_NON_WRITEABLE,
    };
    nir_intrinsic_instr proof = op;
    proof.instr.block = &first;
    op.src[0] = (source){&desc, &op.instr, false};
    desc.users[0] = &op.src[0];
    proof.src[0] = (source){&desc, &proof.instr, false};
    proof.src[1] = (source){&desc, &proof.instr, false};
    assert(!ir3_hoist_bound_ssbo(&op.instr, NULL));
    desc.users[1] = &proof.src[1];
    assert(!ir3_hoist_bound_ssbo(&op.instr, NULL));
    desc.users[1] = &proof.src[0];
    assert(ir3_hoist_bound_ssbo(&op.instr, NULL));
    op.src[0].ssa = &unrelated;
    assert(!ir3_hoist_bound_ssbo(&op.instr, NULL));
    op.src[0].ssa = &desc;
    for (unsigned flags = 0; flags < 32; ++flags)
    for (int size = 16; size <= 64; size *= 2)
    for (int width = 1; width <= 4; ++width)
    for (int bits = 0; bits < 128; ++bits) {
        op.access = flags;
        op.def.bit_size = size;
        op.def.num_components = width;
        desc.bindless = !(bits & 1);
        proof.instr.block = bits & 2 ? &branch : &first;
        proof.access = bits & 4 ? 0 : ACCESS_CAN_REORDER;
        proof.src[0].is_if = bits & 8;
        proof.intrinsic = bits & 16 ? 0 : nir_intrinsic_load_ssbo;
        op.intrinsic = bits & 32 ? 0 : nir_intrinsic_load_ssbo;
        op.instr.type = bits & 64 ? 0 : nir_instr_type_intrinsic;
        assert(ir3_hoist_bound_ssbo(&op.instr, NULL) ==
               (size == 32 && width == 1 && flags == 3 && bits == 0));
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "hoist"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                           input=source, text=True, check=True)
            subprocess.run([exe], check=True)

    @unittest.skipUnless(shutil.which("cc"), "requires C compiler")
    def test_fragment_stage_gate(self):
        lines = PATCH.with_name("ir3-fragment.patch").read_text().splitlines()
        code = "\n".join(line[1:] for line in lines if line.startswith("+"))
        start = code.index("static bool\nir3_can_hoist_ssbo")
        policy = code[start:code.index("\n}", start) + 2]
        source = """
#include <stdbool.h>
#include <assert.h>
enum { MESA_SHADER_VERTEX, MESA_SHADER_FRAGMENT, MESA_SHADER_COMPUTE, MESA_SHADER_GEOMETRY };
typedef struct { struct { struct { bool uses_discard; } fs; } info; } nir_shader;
struct info { struct { bool has_isam_v; } props; };
struct compiler { unsigned gen; const struct info *info; };
struct ir3_shader_variant { unsigned type; const struct compiler *compiler; };
""" + policy + """
int main(void) {
    for (unsigned stage = 0; stage < 4; ++stage)
    for (unsigned gen = 6; gen <= 9; ++gen)
    for (unsigned flags = 0; flags < 4; ++flags) {
        const struct info hw = {.props.has_isam_v = flags & 1};
        const struct compiler c = {gen, &hw};
        const struct ir3_shader_variant v = {stage, &c};
        const nir_shader s = {.info.fs.uses_discard = flags & 2};
        bool active = stage == MESA_SHADER_COMPUTE ||
                      (stage == MESA_SHADER_FRAGMENT && flags == 1);
        assert(ir3_can_hoist_ssbo(&s, &v) == (gen == 8 && (flags & 1) && active));
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "stage"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-", "-o", exe],
                           input=source, text=True, check=True)
            subprocess.run([exe], check=True)

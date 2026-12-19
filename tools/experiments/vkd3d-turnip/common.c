#include "ir3_nir.c"

enum scenario {
   CHAIN,
   DONT_FLATTEN,
   EMPTY,
   DIFFERENT,
   LOAD,
   SCENARIOS,
};

static nir_def *
make_value(nir_builder *b, nir_def *index, nir_def *value, unsigned length)
{
   for (unsigned k = 0; k < length; k++) {
      value = nir_ixor(b, value, nir_ushr_imm(b, value, 13));
      value = nir_iadd(b, nir_imul_imm(b, value, 65521), nir_ixor(b, index, nir_imm_int(b, k)));
   }
   return value;
}

static bool
test_branch(enum scenario test, unsigned length, unsigned index)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "common");
   nir_shader *s = b.shader;
   s->info.workgroup_size[0] = 64;
   s->info.workgroup_size[1] = s->info.workgroup_size[2] = 1;
   nir_def *fixed = nir_imm_int(&b, index);
   nir_def *id = nir_load_local_invocation_index(&b);
   nir_def *zero = nir_imm_int(&b, 0);
   nir_def *a = nir_imm_int(&b, 17);
   nir_def *c = nir_imm_int(&b, 41);
   nir_if *branch = nir_push_if(&b, nir_ine_imm(&b, id, 0));
   if (test == DONT_FLATTEN)
      branch->control = nir_selection_control_dont_flatten;
   nir_def *left = test == LOAD ? nir_load_ssbo(&b, 1, 32, zero, zero, .align_mul = 4) :
      test == DIFFERENT ? nir_isub(&b, id, a) : make_value(&b, id, a, length);
   nir_store_ssbo(&b, left, zero, zero, .align_mul = 4);
   nir_push_else(&b, branch);
   if (test != EMPTY) {
      nir_def *right = test == LOAD ? nir_load_ssbo(&b, 1, 32, zero, zero, .align_mul = 4) :
         test == DIFFERENT ? nir_isub(&b, a, id) : make_value(&b, id, a, length);
      nir_store_ssbo(&b, nir_ixor(&b, right, c), zero, zero, .align_mul = 4);
   }
   nir_pop_if(&b, branch);
   nir_opt_cse(s);
   nir_validate_shader(s, "before sharing");
   bool changed = ir3_share_alu(s);
   nir_validate_shader(s, "after sharing");

   nir_block *then_block = nir_if_first_then_block(branch);
   nir_block *else_block = nir_if_first_else_block(branch);
   bool failed = changed != (test == CHAIN);
   failed |= (nir_def_block(left) == then_block) == changed;
   if (changed) {
      failed |= ir3_share_alu(s);
      nir_def_replace(id, fixed);
      while (nir_opt_constant_folding(s))
         ;
      nir_validate_shader(s, "after folding");
   }

   uint32_t expected = 17;
   for (unsigned k = 0; k < length; k++)
      expected = (expected ^ (expected >> 13)) * 65521u + (index ^ k);

   unsigned writes = 0, reads = 0;
   nir_foreach_block (block, b.impl) {
      nir_foreach_instr (instr, block) {
         if (instr->type != nir_instr_type_intrinsic)
            continue;
         nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
         if (intr->intrinsic != nir_intrinsic_store_ssbo && intr->intrinsic != nir_intrinsic_load_ssbo)
            continue;
         failed |= block != then_block && block != else_block;
         if (intr->intrinsic == nir_intrinsic_load_ssbo) {
            reads++;
            continue;
         }
         writes++;
         if (changed)
            failed |= !nir_src_is_const(intr->src[0]) ||
               nir_src_as_uint(intr->src[0]) != (block == then_block ? expected : expected ^ 41u);
      }
   }
   failed |= writes != (test == EMPTY ? 1 : 2) || reads != (test == LOAD ? 2 : 0);
   ralloc_free(s);
   return !failed;
}

int
main(void)
{
   unsigned tests = 0;
   for (unsigned length = 1; length <= 32; length *= 2) {
      for (unsigned index = 0; index < 64; index++) {
         for (enum scenario kind = CHAIN; kind < SCENARIOS; kind++) {
            if (!test_branch(kind, length, index)) {
               fprintf(stderr, "case %u, length %u, index %u failed\n", kind, length, index);
               return 1;
            }
            tests++;
         }
      }
   }
   printf("%u branch tests passed\n", tests);
   return 0;
}

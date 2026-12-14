#include "ir3_nir.c"

enum scenario {
   NORMAL, MIXED_WIDTH, VOLATILE, COHERENT, WRITABLE, ORDERED, NO_DESCRIPTOR,
   DIFFERENT_BINDING, DIVERGENT_ADDRESS, DIVERGENT_BINDING, WRONG_BASE,
   PAST_END, NO_END, NO_LOOP, UNALIGNED, FEW_FIELDS, UNIQUE, INTERNAL, LAST_CASE
};

static int
run_case(enum scenario test, unsigned width)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "record fields");
   nir_shader *s = b.shader;
   s->info.internal = test == INTERNAL;
   s->info.workgroup_size[0] = 64;
   s->info.workgroup_size[1] = s->info.workgroup_size[2] = 1;
   nir_def *lane = nir_channel(&b, nir_load_local_invocation_id(&b), 0);
   nir_def *group = nir_channel(&b, nir_load_workgroup_id(&b), 0);
   nir_def *zero = nir_imm_int(&b, 0);
   nir_def *idx = test == DIVERGENT_BINDING ? lane : zero;
   nir_def *desc = test == NO_DESCRIPTOR ? zero :
      nir_bindless_resource_ir3(&b, 32, idx, .desc_set = 1);
   nir_def *other = nir_bindless_resource_ir3(&b, 32, zero, .desc_set = 2);
   const unsigned flags = ACCESS_CAN_REORDER | ACCESS_NON_WRITEABLE;
   unsigned access = flags;
   if (test == VOLATILE)
      access = ACCESS_VOLATILE | ACCESS_NON_WRITEABLE;
   if (test == COHERENT)
      access = ACCESS_COHERENT | ACCESS_NON_WRITEABLE;
   if (test == WRITABLE)
      access = ACCESS_CAN_REORDER;
   if (test == ORDERED)
      access = ACCESS_NON_WRITEABLE;

   if (test != NO_LOOP)
      nir_push_loop(&b);
   nir_def *base = nir_ishl_imm(&b, test == DIVERGENT_ADDRESS ? lane : group, 8);
   nir_def *input = nir_load_ssbo(&b, 4, 32, desc, base, .access = flags, .align_mul = 4);
   if (test != NO_END)
      nir_load_ssbo(&b, 1, 32, desc, nir_iadd_imm(&b, base, 128), .access = flags, .align_mul = 4);
   unsigned count = test == FEW_FIELDS ? 3 : 4;
   nir_def *sums[4];
   for (unsigned i = 0; i < count; i++) {
      nir_push_if(&b, nir_ieq_imm(&b, nir_channel(&b, input, i), i));
      unsigned offset = test == PAST_END ? 128 : test == UNIQUE ? 16 + 16 * i : 16;
      unsigned n = test == MIXED_WIDTH ? i + 1 : width;
      nir_def *address = nir_iadd_imm(&b, test == WRONG_BASE ? lane : base, offset);
      nir_def *value = nir_load_ssbo(&b, n, 32, test == DIFFERENT_BINDING ? other : desc,
                                     address, .access = access, .align_mul = test == UNALIGNED ? 2 : 4);
      sums[i] = nir_channel(&b, value, n - 1);
      nir_store_ssbo(&b, sums[i], other, base, .align_mul = 4);
      nir_pop_if(&b, NULL);
   }
   if (test != NO_LOOP) {
      nir_jump(&b, nir_jump_break);
      nir_pop_loop(&b, NULL);
   }
   nir_validate_shader(s, "before");
   bool progress = reuse_uniform_records(s);
   nir_validate_shader(s, "after");
   bool expected = test == NORMAL || test == MIXED_WIDTH;
   unsigned reads = 0;
   nir_foreach_block(block, nir_shader_get_entrypoint(s)) {
      nir_foreach_instr(instr, block) {
         if (instr->type == nir_instr_type_intrinsic &&
             nir_instr_as_intrinsic(instr)->intrinsic == nir_intrinsic_load_ssbo)
            reads++;
      }
   }
   if (progress != expected || reads != (test == NO_END ? 1 : 2) + (expected ? 1 : count) ||
       reuse_uniform_records(s)) {
      fprintf(stderr, "case %d width %u progress %d reads %u\n", test, width, progress, reads);
      return 1;
   }
   ralloc_free(s);
   return 0;
}

int main(void)
{
   for (unsigned test = 0; test < LAST_CASE; test++)
      for (unsigned width = 1; width <= 4; width++)
         if (run_case(test, width))
            return 1;
   printf("%d NIR cases passed\n", LAST_CASE * 4);
   return 0;
}

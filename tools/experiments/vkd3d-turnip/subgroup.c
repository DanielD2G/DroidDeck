#include "ir3_nir.c"

enum scenario {
   SIMPLE, PARTIAL_WAVE, SHORT, OTHER_BINDING, DIVERGENT, EARLY_USE,
   DEPENDENCY, SIDE_EFFECT, VOLATILE_READ, INTERNAL, LAST_CASE
};

static int
run_case(enum scenario test, unsigned width)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "uniform reads");
   nir_shader *s = b.shader;
   s->info.internal = test == INTERNAL;
   s->info.workgroup_size[0] = 64;
   s->info.workgroup_size[1] = 1;
   s->info.workgroup_size[2] = 1;
   nir_def *lane = nir_channel(&b, nir_load_local_invocation_id(&b), 0);
   nir_def *base = nir_ishl_imm(&b, nir_channel(&b, nir_load_workgroup_id(&b), 0), 6);
   nir_def *input = nir_imm_int(&b, 0);
   nir_def *out = nir_imm_int(&b, 1);
   nir_def *offset = nir_ishl_imm(&b, lane, 2);
   if (test == PARTIAL_WAVE)
      nir_push_if(&b, nir_ine_imm(&b, nir_iand_imm(&b, lane, 1), 0));

   nir_def *data[4], *prior = NULL;
   unsigned count = test == SHORT ? 3 : 4;
   for (unsigned i = 0; i < count; i++) {
      nir_def *addr = nir_iadd_imm(&b, base, 16 * i);
      nir_def *binding = input;
      unsigned flags = ACCESS_CAN_REORDER | ACCESS_NON_WRITEABLE;
      if (i == 2) {
         if (test == OTHER_BINDING)
            binding = nir_imm_int(&b, 2);
         if (test == DIVERGENT)
            addr = offset;
         if (test == DEPENDENCY)
            addr = nir_iand_imm(&b, nir_channel(&b, data[1], 0), 0x30);
         if (test == EARLY_USE)
            prior = nir_iadd_imm(&b, nir_channel(&b, data[0], 0), 17);
         if (test == SIDE_EFFECT)
            nir_store_ssbo(&b, base, out, offset, .align_mul = 4);
         if (test == VOLATILE_READ)
            flags = ACCESS_VOLATILE | ACCESS_NON_WRITEABLE;
      }
      data[i] = nir_load_ssbo(&b, width, 32, binding, addr, .access = flags, .align_mul = 4);
   }
   nir_def *sum = prior ? prior : base;
   for (unsigned i = 0; i < count; i++)
      for (unsigned j = 0; j < width; j++)
         sum = nir_iadd(&b, sum, nir_channel(&b, data[i], j));
   nir_store_ssbo(&b, sum, out, offset, .align_mul = 4);
   if (test == PARTIAL_WAVE)
      nir_pop_if(&b, NULL);

   nir_validate_shader(s, "before");
   bool changed = share_uniform_ssbo(s);
   nir_validate_shader(s, "after");
   unsigned loads = 0, elections = 0, broadcasts = 0;
   nir_foreach_block(block, nir_shader_get_entrypoint(s)) {
      nir_foreach_instr(instr, block) {
         if (instr->type != nir_instr_type_intrinsic)
            continue;
         nir_intrinsic_op op = nir_instr_as_intrinsic(instr)->intrinsic;
         loads += op == nir_intrinsic_load_ssbo;
         elections += op == nir_intrinsic_elect;
         broadcasts += op == nir_intrinsic_read_first_invocation;
      }
   }
   ralloc_free(s);
   bool eligible = test == SIMPLE || test == PARTIAL_WAVE;
   if (changed != eligible || loads != count || elections != eligible ||
       broadcasts != (eligible ? 4 * width : 0)) {
      fprintf(stderr, "case %d width %u changed %d loads %u elections %u broadcasts %u\n",
              test, width, changed, loads, elections, broadcasts);
      return 1;
   }
   return 0;
}

int main(void)
{
   for (unsigned test = 0; test < LAST_CASE; test++)
      for (unsigned width = 1; width <= 4; width++)
         if (run_case(test, width))
            return 1;
   puts("40 NIR cases passed");
   return 0;
}

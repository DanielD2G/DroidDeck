#include "ir3_nir.c"

enum scenario {
   NORMAL, REVERSE, TWO_GROUPS, INTERNAL, EXPLICIT, ZEROED, VOLATILE_LOAD,
   COHERENT_STORE, VOLATILE_VAR, DIFFERENT_LENGTH, SHORT, EXTRA, MISSING_LOAD,
   REPEATED_INDEX, SPLIT_BLOCK, MIXED_INDEX, OUT_OF_ORDER, BARRIER, MANY,
   ATOMIC, COPIED, INTEGER, TEST_COUNT,
};

static void
layout(const struct glsl_type *type, unsigned *size, unsigned *align)
{
   *size = 4 * glsl_get_vector_elements(type);
   *align = 4;
}

static int
run_case(enum scenario test, unsigned slot, unsigned length)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "shared triples");
   nir_shader *s = b.shader;
   s->info.workgroup_size[0] = 64;
   s->info.workgroup_size[1] = s->info.workgroup_size[2] = 1;
   s->info.internal = test == INTERNAL;
   s->info.shared_memory_explicit_layout = test == EXPLICIT;
   s->info.zero_initialize_shared_memory = test == ZEROED;

   unsigned n = test == TWO_GROUPS ? 6 : test == SHORT ? 2 :
                test == EXTRA ? 4 : test == MANY ? 15 : 3;
   nir_variable *vars[15];
   nir_def *idx = nir_load_local_invocation_index(&b);
   nir_def *alternate = nir_iand_imm(&b, nir_iadd_imm(&b, idx, 1), 63);
   nir_def *zero = nir_imm_int(&b, 0);
   for (unsigned k = 0; k < n; k++) {
      const struct glsl_type *type = test == INTEGER ? glsl_uint_type() : glsl_float_type();
      unsigned count = length + (test == DIFFERENT_LENGTH && k == 2);
      vars[k] = nir_variable_create(s, nir_var_mem_shared,
         glsl_array_type(type, count, test == EXPLICIT ? 4 : 0), "component");
      if (test == VOLATILE_VAR && k == 1)
         vars[k]->data.access = ACCESS_VOLATILE;
      nir_deref_instr *dst = nir_build_deref_array(&b, nir_build_deref_var(&b, vars[k]), idx);
      nir_store_deref_with_access(&b, dst, nir_imm_int(&b, k + 1), 1,
                                  test == COHERENT_STORE ? ACCESS_COHERENT : 0);
   }
   if (test == COPIED)
      nir_copy_var(&b, vars[0], vars[1]);
   if (test == ATOMIC) {
      nir_deref_instr *addr = nir_build_deref_array(&b, nir_build_deref_var(&b, vars[0]), idx);
      nir_deref_atomic(&b, 32, &addr->def, zero, .atomic_op = nir_atomic_op_xchg);
   }
   nir_barrier(&b, SCOPE_WORKGROUP, SCOPE_WORKGROUP, NIR_MEMORY_ACQ_REL, nir_var_mem_shared);
   nir_def *pos = nir_imm_int(&b, slot);
   nir_def *sum = zero;
   for (unsigned k = 0; k < n; k++) {
      unsigned c = test == REVERSE ? n - 1 - k : test == REPEATED_INDEX && k == 1 ? 0 : k;
      if (test == MISSING_LOAD && k == 2)
         continue;
      if (test == BARRIER && k == 1)
         nir_barrier(&b, SCOPE_WORKGROUP, SCOPE_WORKGROUP, NIR_MEMORY_ACQ_REL, nir_var_mem_shared);
      if (test == SPLIT_BLOCK && k == 1)
         nir_push_if(&b, nir_ieq(&b, idx, zero));
      nir_deref_instr *src = nir_build_deref_array(&b, nir_build_deref_var(&b, vars[c]),
         test == MIXED_INDEX && k == 1 ? alternate : pos);
      nir_def *v = nir_load_deref_with_access(&b, src, test == VOLATILE_LOAD ? ACCESS_VOLATILE : 0);
      if (test == OUT_OF_ORDER && k == 1)
         nir_store_deref(&b, src, v, 1);
      if (test == SPLIT_BLOCK && k == 1) {
         nir_pop_if(&b, NULL);
         v = nir_if_phi(&b, v, zero);
      }
      sum = nir_iadd(&b, sum, v);
   }
   nir_store_ssbo(&b, sum, zero, nir_ishl_imm(&b, idx, 2), .align_mul = 4);
   nir_validate_shader(s, "before interleaving");
   bool changed = ir3_interleave_shared(s);
   nir_validate_shader(s, "after interleaving");
   bool expected = test == NORMAL || test == TWO_GROUPS || test == REVERSE;
   bool fail = changed != expected;
   if (changed) {
      b.cursor = nir_before_instr(nir_def_instr(idx));
      nir_def_replace(idx, nir_imm_int(&b, slot));
      nir_lower_vars_to_explicit_types(s, nir_var_mem_shared, layout);
      nir_lower_explicit_io(s, nir_var_mem_shared, nir_address_format_32bit_offset);
      while (nir_opt_constant_folding(s))
         ;
      nir_validate_shader(s, "after addressing");
      unsigned loads = 0, stores = 0, barriers = 0;
      nir_foreach_block (block, b.impl) {
         nir_foreach_instr (instr, block) {
            if (instr->type != nir_instr_type_intrinsic)
               continue;
            nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
            bool store = intr->intrinsic == nir_intrinsic_store_shared;
            if (intr->intrinsic == nir_intrinsic_barrier)
               barriers++;
            if (!store && intr->intrinsic != nir_intrinsic_load_shared)
               continue;
            unsigned k = store ? stores++ : loads++;
            if (!store && test == REVERSE)
               k = n - 1 - k;
            nir_src offset = intr->src[store];
            unsigned address = 4 * (3 * length * (k / 3) + 3 * slot + (k % 3));
            fail |= !nir_src_is_const(offset) ||
                    nir_src_as_uint(offset) + nir_intrinsic_base(intr) != address;
            if (store)
               fail |= !nir_src_is_const(intr->src[0]) || nir_src_as_uint(intr->src[0]) != k + 1;
         }
      }
      fail |= loads != n || stores != n || barriers != 1 || s->info.shared_size != n * length * 4;
   }
   if (fail)
      fprintf(stderr, "case=%d slot=%u length=%u changed=%d\n", test, slot, length, changed);
   ralloc_free(s);
   return fail;
}

int
main(void)
{
   glsl_type_singleton_init_or_ref();
   unsigned cases = 0;
   for (int t = 0; t < TEST_COUNT; t++) {
      for (unsigned slot = 0; slot < (t <= TWO_GROUPS ? 64 : 1); slot++) {
         if (run_case(t, slot, 64))
            return 1;
         cases++;
      }
   }
   const unsigned sizes[] = {512, 1152, 2304};
   for (unsigned i = 0; i < ARRAY_SIZE(sizes); i++) {
      for (unsigned k = 0; k < sizes[i]; k++) {
         if (run_case(i == 2 ? REVERSE : TWO_GROUPS, k, sizes[i]))
            return 1;
         cases++;
      }
   }
   glsl_type_singleton_decref();
   printf("%u shared memory interleaving tests passed\n", cases);
   return 0;
}

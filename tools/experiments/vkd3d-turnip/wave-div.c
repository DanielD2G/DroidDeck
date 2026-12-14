#include "ir3_nir.c"

enum scenario {
   DIV, MOD, SIGNED_DIV, SIGNED_MOD, OTHER_SIZE, INDIRECT, NARROW, WIDE, VECTOR,
   SCENARIOS,
};

static int
run_case(enum scenario test, uint32_t size, uint32_t value)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "wave division");
   nir_shader *s = b.shader;
   s->info.workgroup_size[0] = 128;
   s->info.workgroup_size[1] = s->info.workgroup_size[2] = 1;
   nir_def *zero = nir_imm_int(&b, 0);
   nir_def *fixed = nir_imm_int(&b, size);
   nir_def *wave = nir_load_subgroup_size(&b);
   nir_def *den = wave;
   nir_def *num = nir_imm_int(&b, value);
   switch (test) {
   case OTHER_SIZE:
      den = nir_load_num_subgroups(&b);
      break;
   case INDIRECT:
      den = nir_iadd_imm(&b, den, 3);
      break;
   case NARROW:
      den = nir_u2u16(&b, den);
      num = nir_u2u16(&b, num);
      break;
   case WIDE:
      den = nir_u2u64(&b, den);
      num = nir_u2u64(&b, num);
      break;
   case VECTOR:
      num = nir_vec2(&b, num, zero);
      break;
   default:
      break;
   }
   nir_def *result;
   switch (test) {
   case MOD: result = nir_umod(&b, num, den); break;
   case SIGNED_DIV: result = nir_idiv(&b, num, den); break;
   case SIGNED_MOD: result = nir_imod(&b, num, den); break;
   default: result = nir_udiv(&b, num, den); break;
   }
   nir_store_ssbo(&b, result, zero, zero, .align_mul = 8);
   nir_validate_shader(s, "before");
   bool changed = nir_shader_lower_instructions(s, ir3_subgroup_div_filter, ir3_subgroup_div, NULL);
   nir_validate_shader(s, "after");
   int failed = changed != (test == DIV || test == MOD);
   if (changed) {
      nir_def_replace(wave, fixed);
      while (nir_opt_constant_folding(s))
         ;
      nir_opt_dce(s);
      nir_validate_shader(s, "specialized");
      unsigned stores = 0;
      nir_foreach_block (block, b.impl) {
         nir_foreach_instr (instr, block) {
            if (instr->type != nir_instr_type_intrinsic)
               continue;
            nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
            if (intr->intrinsic != nir_intrinsic_store_ssbo)
               continue;
            stores++;
            uint32_t expected = test == DIV ? value / size : value % size;
            failed |= !nir_src_is_const(intr->src[0]) || nir_src_as_uint(intr->src[0]) != expected;
         }
      }
      failed |= stores != 1;
   }
   ralloc_free(s);
   if (failed)
      fprintf(stderr, "scenario=%u size=%u value=%u changed=%d\n", test, size, value, changed);
   return failed;
}

enum shared_case {
   BASIC, PARTIAL, API_HALF, API_DYNAMIC, DOUBLE, DYNAMIC, LARGE, INTERNAL,
   OLD_GEN, SMALL_WAVE, BAD_MAX, EXPLICIT_LAYOUT, ZERO_INIT, VOLATILE_LOAD,
   COHERENT_STORE, UNRELATED, REMAINDER, LOOP, SHARED_CASES,
};

static int
run_shared_case(enum shared_case test)
{
   const struct fd_dev_info info = {.threadsize_base = test == SMALL_WAVE ? 32 : 64};
   const struct ir3_compiler compiler = {.gen = test == OLD_GEN ? 7 : 8, .info = &info};
   enum ir3_wavesize_option api = test == API_HALF ? IR3_HALF_ONLY :
                                  test == API_DYNAMIC ? IR3_SINGLE_OR_DOUBLE : IR3_SINGLE_ONLY;
   enum ir3_wavesize_option real = test == DOUBLE ? IR3_DOUBLE_ONLY : IR3_SINGLE_ONLY;
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "one wave");
   nir_shader *s = b.shader;
   s->info.workgroup_size_variable = test == DYNAMIC;
   if (!s->info.workgroup_size_variable) {
      s->info.workgroup_size[0] = test == PARTIAL ? 7 : test == LARGE ? 9 : 8;
      s->info.workgroup_size[1] = 8;
      s->info.workgroup_size[2] = 1;
   }
   s->info.min_subgroup_size = 32;
   s->info.max_subgroup_size = test == BAD_MAX ? 128 : 64;
   s->info.internal = test == INTERNAL;
   s->info.shared_memory_explicit_layout = test == EXPLICIT_LAYOUT;
   s->info.zero_initialize_shared_memory = test == ZERO_INIT;
   nir_variable *var = nir_variable_create(s, nir_var_mem_shared,
      glsl_array_type(glsl_uint_type(), 8, test == EXPLICIT_LAYOUT ? 4 : 0), "data");
   nir_def *index = nir_load_local_invocation_index(&b);
   nir_def *size = nir_load_subgroup_size(&b);
   nir_def *dividend = test == UNRELATED ? nir_iadd_imm(&b, index, 1) : index;
   nir_def *slot = test == REMAINDER ? nir_umod(&b, dividend, size) : nir_udiv(&b, dividend, size);
   nir_def *zero = nir_imm_int(&b, 0);
   nir_push_if(&b, nir_elect(&b, 1));
   nir_deref_instr *dest = nir_build_deref_array(&b, nir_build_deref_var(&b, var), slot);
   nir_store_deref_with_access(&b, dest, index, 1, test == COHERENT_STORE ? ACCESS_COHERENT : 0);
   nir_pop_if(&b, NULL);
   nir_barrier(&b, SCOPE_WORKGROUP, SCOPE_WORKGROUP, NIR_MEMORY_ACQ_REL, nir_var_mem_shared);
   if (test == LOOP)
      nir_push_loop(&b);
   nir_deref_instr *src = nir_build_deref_array_imm(&b, nir_build_deref_var(&b, var), 0);
   nir_def *value = nir_load_deref_with_access(&b, src, test == VOLATILE_LOAD ? ACCESS_VOLATILE : 0);
   nir_store_ssbo(&b, value, zero, nir_imul_imm(&b, index, 4), .align_mul = 4);
   if (test == LOOP) {
      nir_push_if(&b, nir_ine_imm(&b, value, 0));
      nir_jump(&b, nir_jump_break);
      nir_pop_if(&b, NULL);
      nir_pop_loop(&b, NULL);
   }
   nir_validate_shader(s, "before shared");
   bool changed = ir3_nir_opt_single_wave_shared(s, &compiler, api, real);
   nir_validate_shader(s, "after shared");
   unsigned reads = 0, writes = 0, barriers = 0, stores = 0;
   nir_foreach_block (block, b.impl) {
      nir_foreach_instr (instr, block) {
         if (instr->type != nir_instr_type_intrinsic)
            continue;
         nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
         reads += intr->intrinsic == nir_intrinsic_load_deref;
         writes += intr->intrinsic == nir_intrinsic_store_deref;
         stores += intr->intrinsic == nir_intrinsic_store_ssbo;
         barriers += intr->intrinsic == nir_intrinsic_barrier &&
                     nir_intrinsic_execution_scope(intr) == SCOPE_WORKGROUP &&
                     nir_intrinsic_memory_scope(intr) == SCOPE_WORKGROUP &&
                     nir_intrinsic_memory_semantics(intr) == NIR_MEMORY_ACQ_REL &&
                     nir_intrinsic_memory_modes(intr) == nir_var_mem_shared;
      }
   }
   bool promoted = test == BASIC || test == PARTIAL;
   bool fail = changed != (promoted || test == LOOP) || stores != 1 || barriers != 1 ||
               reads != !promoted || writes != !promoted || s->info.min_subgroup_size != 32;
   if (fail)
      fprintf(stderr, "case=%u changed=%d read=%u write=%u barrier=%u out=%u\n",
              test, changed, reads, writes, barriers, stores);
   ralloc_free(s);
   return fail;
}

int
main(void)
{
   unsigned cases = 0;
   for (unsigned size = 32; size <= 128; size *= 2) {
      uint32_t values[] = {0, 1, size - 1, size, size + 1, 2 * size - 1,
                           0x7fffffff, 0x80000000, 0xfffffffe, 0xffffffff};
      for (unsigned i = 0; i < ARRAY_SIZE(values); i++) {
         for (int t = 0; t < SCENARIOS; t++) {
            if (run_case(t, size, values[i]))
               return 1;
            cases++;
         }
      }
   }
   glsl_type_singleton_init_or_ref();
   for (int t = 0; t < SHARED_CASES; t++) {
      if (run_shared_case(t))
         return 1;
   }
   glsl_type_singleton_decref();
   printf("%u wave division and %u shared memory tests passed\n", cases, SHARED_CASES);
   return 0;
}

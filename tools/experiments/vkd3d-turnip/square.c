#include "ir3_nir.c"

enum scenario {
   VALID, INTERNAL, DYNAMIC, SHARED, WIDE, DERIVATIVE, THIN, SHORT, DEPTH,
   NO_BRANCH, NO_TEX, GLOBAL_ID, LOCAL_INDEX, SUBGROUP_ID, LANE, BALLOT,
   SCENARIOS,
};

static int
run_case(enum scenario test, unsigned width, unsigned height, unsigned x, unsigned y)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "square");
   nir_shader *s = b.shader;
   s->info.internal = test == INTERNAL;
   s->info.shared_size = test == SHARED ? 4 : 0;
   s->info.uses_wide_subgroup_intrinsics = test == WIDE;
   s->info.derivative_group = test == DERIVATIVE ? DERIVATIVE_GROUP_QUADS : DERIVATIVE_GROUP_NONE;
   s->info.workgroup_size_variable = test == DYNAMIC;
   if (test != DYNAMIC) {
      s->info.workgroup_size[0] = test == THIN ? 8 : width;
      s->info.workgroup_size[1] = test == SHORT ? 4 : height;
      s->info.workgroup_size[2] = test == DEPTH ? 2 : 1;
   }

   nir_def *fixed = nir_imm_ivec3(&b, x, y, 0);
   nir_def *id = nir_load_local_invocation_id(&b);
   nir_def *zero = nir_imm_int(&b, 0);
   switch (test) {
   case GLOBAL_ID: nir_load_global_invocation_id(&b, 32); break;
   case LOCAL_INDEX: nir_load_local_invocation_index(&b); break;
   case SUBGROUP_ID: nir_load_subgroup_id(&b); break;
   case LANE: nir_load_subgroup_invocation(&b); break;
   case BALLOT: nir_ballot(&b, 2, 32, nir_imm_true(&b)); break;
   default: break;
   }

   nir_def *pixel = test == NO_TEX ? zero :
      nir_channel(&b, nir_txf(&b, nir_trim_vector(&b, id, 2), .lod = zero,
                              .dim = GLSL_SAMPLER_DIM_2D, .dest_type = nir_type_uint32), 0);
   if (test != NO_BRANCH)
      nir_push_if(&b, nir_ine_imm(&b, pixel, 0));
   nir_store_ssbo(&b, id, zero, zero, .align_mul = 4);
   if (test != NO_BRANCH)
      nir_pop_if(&b, NULL);
   nir_validate_shader(s, "before");
   bool changed = ir3_square_waves(s);
   nir_validate_shader(s, "after");
   bool failed = changed != (test == VALID);
   if (changed) {
      nir_def_replace(id, fixed);
      while (nir_opt_constant_folding(s))
         ;
      nir_opt_dce(s);
      nir_validate_shader(s, "after substitution");
      unsigned count = 0;
      nir_foreach_block (block, b.impl) {
         nir_foreach_instr (instr, block) {
            if (instr->type != nir_instr_type_intrinsic)
               continue;
            nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
            if (intr->intrinsic != nir_intrinsic_store_ssbo)
               continue;
            count++;
            nir_src src = intr->src[0];
            unsigned tile = (y / 4) * (width / 4) + x / 4;
            unsigned wave = tile / 4;
            unsigned u = (wave % (width / 16)) * 16 + (y / 4 % 2) * 8 + x % 8;
            unsigned v = (y / 8) * 8 + (tile % 4 / 2) * 4 + y % 4;
            failed |= !nir_src_is_const(src) ||
                      nir_src_comp_as_uint(src, 0) != u ||
                      nir_src_comp_as_uint(src, 1) != v ||
                      nir_src_comp_as_uint(src, 2) != 0;
         }
      }
      failed |= count != 1;
   }
   ralloc_free(s);
   return failed;
}

int
main(void)
{
   unsigned tested = 0;
   for (unsigned w = 16; w <= 128; w += 16) {
      for (unsigned h = 8; w * h <= 1024; h += 8) {
         for (unsigned i = 0; i < w * h; i++) {
            if (run_case(VALID, w, h, i % w, i / w)) {
               fprintf(stderr, "bad local id at %u,%u in %ux%u\n", i % w, i / w, w, h);
               return 1;
            }
            tested++;
         }
      }
   }
   for (enum scenario test = INTERNAL; test < SCENARIOS; test++) {
      if (run_case(test, 16, 16, 0, 0)) {
         fprintf(stderr, "unexpected permutation in scenario %u\n", test);
         return 1;
      }
   }
   printf("%u coordinates, %u exclusions\n", tested, SCENARIOS - 1);
   return 0;
}

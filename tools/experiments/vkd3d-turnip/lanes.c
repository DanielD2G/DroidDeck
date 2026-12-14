#include "ir3_nir.c"

enum scenario {
   VALID, SHORT_GROUP, VARIABLE, OTHER, DIVERGENT, OFFSET, BARRIER,
   PARTIAL, MIXED, INTERNAL, INTEGER, NONUNIFORM, SCENARIOS
};

static int
run_case(enum scenario test, unsigned count)
{
   const nir_shader_compiler_options options = {0};
   nir_builder b = nir_builder_init_simple_shader(MESA_SHADER_COMPUTE, &options, "buffer texels");
   nir_shader *s = b.shader;
   s->info.internal = test == INTERNAL;
   s->info.workgroup_size[0] = test == SHORT_GROUP ? 3 : 8;
   s->info.workgroup_size[1] = test == SHORT_GROUP ? 1 : 8;
   s->info.workgroup_size[2] = 1;
   if (test == VARIABLE) {
      s->info.workgroup_size_variable = true;
      memset(s->info.workgroup_size, 0, sizeof(s->info.workgroup_size));
   }
   nir_def *id = nir_channel(&b, nir_load_local_invocation_id(&b), 0);
   nir_def *base = test == DIVERGENT ? id : nir_channel(&b, nir_load_workgroup_id(&b), 0);
   nir_def *zero = nir_imm_int(&b, 0);
   nir_def *input = nir_bindless_resource_ir3(&b, 32, zero, .desc_set = 1);
   nir_def *other = nir_bindless_resource_ir3(&b, 32, zero, .desc_set = 2);
   nir_def *values[8];
   if (test == PARTIAL)
      nir_push_if(&b, nir_ine_imm(&b, nir_iand_imm(&b, id, 1), 0));
   for (unsigned i = 0; i < count; i++) {
      if (i && test == BARRIER)
         nir_store_ssbo(&b, zero, zero, id, .align_mul = 1);
      nir_tex_instr *t = nir_tex_instr_create(s, 3);
      t->op = nir_texop_txf;
      t->sampler_dim = GLSL_SAMPLER_DIM_BUF;
      t->dest_type = (test == INTEGER || (test == MIXED && i % 2)) ?
         nir_type_uint32 : nir_type_float32;
      t->coord_components = 1;
      t->texture_non_uniform = test == NONUNIFORM;
      nir_def *addr = i ? nir_iadd_imm(&b, base, i * (test == OFFSET ? 2 : 1)) : base;
      t->src[0].src_type = nir_tex_src_texture_handle;
      t->src[0].src = nir_src_for_ssa(test == OTHER && i % 2 ? other : input);
      t->src[1].src_type = nir_tex_src_coord;
      t->src[1].src = nir_src_for_ssa(addr);
      t->src[2].src_type = nir_tex_src_lod;
      t->src[2].src = nir_src_for_ssa(zero);
      nir_def_init(&t->instr, &t->def, 4, 32);
      nir_builder_instr_insert(&b, &t->instr);
      values[i] = &t->def;
   }
   nir_def *sum = values[0];
   for (unsigned i = 1; i < count; i++)
      sum = nir_ixor(&b, sum, values[i]);
   nir_store_ssbo(&b, sum, zero, nir_ishl_imm(&b, id, 4), .align_mul = 16);
   if (test == PARTIAL)
      nir_pop_if(&b, NULL);

   nir_validate_shader(s, "before");
   bool changed = ir3_pack_texel_fetches(s);
   nir_opt_dce(s);
   nir_validate_shader(s, "after");
   unsigned loads = 0, mask = 0, reads = 0;
   nir_foreach_block(block, nir_shader_get_entrypoint(s)) {
      nir_foreach_instr(instr, block) {
         loads += instr->type == nir_instr_type_tex;
         if (instr->type != nir_instr_type_intrinsic)
            continue;
         nir_intrinsic_instr *intr = nir_instr_as_intrinsic(instr);
         if (intr->intrinsic == nir_intrinsic_read_invocation) {
            unsigned index = nir_src_as_uint(intr->src[1]);
            if (index >= count || intr->src[0].ssa != values[0])
               return 1;
            mask |= 1u << index;
            reads++;
         }
      }
   }
   bool pack = (test == VALID || test == INTEGER) && count >= 4;
   ralloc_free(s);
   if (pack != changed || loads != (pack ? 1 : count) ||
       reads != (pack ? count : 0) || mask != (pack ? (1u << count) - 1 : 0)) {
      fprintf(stderr, "case %u n=%u changed=%d loads=%u reads=%u mask=%x\n",
              test, count, changed, loads, reads, mask);
      return 1;
   }
   return 0;
}

int
main(void)
{
   unsigned cases = 0;
   for (unsigned n = 1; n <= 8; n++)
      for (int test = 0; test < SCENARIOS; test++) {
         if (run_case(test, n))
            return 1;
         cases++;
      }
   printf("%u lane tests passed\n", cases);
   return 0;
}

from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PATCH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/ir3-vertex.patch"


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class VertexScheduleTest(unittest.TestCase):
    def test_eligibility_and_rejection(self):
        added = "\n".join(line[1:] for line in PATCH.read_text().splitlines() if line.startswith("+"))
        start = added.index("static bool\ntry_vertex_schedule(")
        end = added.index("\n}", added.index("prefer_vertex_schedule(", start)) + 2
        prelude = """
#include <string.h>
#include <stdint.h>
#include <stdbool.h>
#include <assert.h>
struct ir3_info {
   unsigned loops, instrs_count, instrs_per_cat[7], max_waves, max_reg;
   unsigned stp_count, ldp_count, subgroup_size, double_threadsize;
   unsigned nops_count, preamble_instrs_count, sstall, systall;
};
struct ir3_shader_variant {
   struct ir3_info info;
   unsigned pvtmem_size, constlen;
   struct ir3_shader_variant *binning;
   const char *blake3_str;
   bool has_schedule_choice;
};
"""
        cases = r"""
int main(void) {
   struct ir3_shader_variant base = {.info = {
      .loops=0, .instrs_count=1353, .instrs_per_cat={[5]=25},
      .max_waves=10, .max_reg=24, .subgroup_size=64, .nops_count=284,
      .preamble_instrs_count=373, .sstall=111, .systall=17,
   }};
   assert(!try_vertex_schedule(&base));
   base.has_schedule_choice = true;
   assert(try_vertex_schedule(&base));
#define SKIP(field,value) do { struct ir3_shader_variant b=base; b.info.field=value; \
   assert(!try_vertex_schedule(&b)); } while (0)
   SKIP(loops,1);
   SKIP(instrs_count,767);
   SKIP(instrs_per_cat[5],1);
   SKIP(max_waves,0);
   SKIP(max_waves,13);
   SKIP(stp_count,1);
   SKIP(ldp_count,1);

   struct ir3_shader_variant alt=base;
   alt.info.max_waves=12;
   alt.info.max_reg=20;
   alt.info.instrs_count=1325;
   alt.info.nops_count=253;
   alt.info.preamble_instrs_count=374;
   alt.info.sstall=110;
   alt.info.systall=16;
   assert(prefer_vertex_schedule(&base,&alt));
   struct ir3_shader_variant bin={.blake3_str="same"};
   struct ir3_shader_variant other={.blake3_str="other"};
   base.binning=&bin;
   assert(!prefer_vertex_schedule(&base,&alt));
   alt.binning=&bin;
   assert(prefer_vertex_schedule(&base,&alt));
#define REJECT(field,value) do { struct ir3_shader_variant b=alt; b.field=value; \
   assert(!prefer_vertex_schedule(&base,&b)); } while (0)
   REJECT(binning,&other);
   REJECT(constlen,1);
   REJECT(info.max_waves,10);
   REJECT(info.max_reg,24);
   REJECT(info.subgroup_size,32);
   REJECT(info.double_threadsize,1);
   REJECT(info.stp_count,1);
   REJECT(info.ldp_count,1);
   REJECT(pvtmem_size,4);
   REJECT(info.instrs_per_cat[5],26);
   REJECT(info.instrs_per_cat[6],1);
   REJECT(info.instrs_count,1340);
   REJECT(info.nops_count,285);
   REJECT(info.preamble_instrs_count,378);
   REJECT(info.sstall,113);
   REJECT(info.systall,19);
   return 0;
}
"""
        with tempfile.TemporaryDirectory() as directory:
            exe = Path(directory) / "schedule"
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
                input=prelude + added[start:end] + cases,
                text=True,
                check=True,
            )
            subprocess.run([exe], check=True)

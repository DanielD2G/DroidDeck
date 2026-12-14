from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PATCH = (
    Path(__file__).resolve().parents[1]
    / "experiments/vkd3d-turnip/ir3-loop-schedule.patch"
)


@unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
class LoopScheduleTest(unittest.TestCase):
    def test_eligibility_and_rejection(self):
        added = "\n".join(
            line[1:] for line in PATCH.read_text().splitlines() if line.startswith("+")
        )
        start = added.index("static bool\ntry_loop_schedule(")
        end = added.index("\n}", added.index("prefer_loop_schedule(", start)) + 2
        prelude = """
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
   unsigned pvtmem_size;
   bool has_schedule_choice;
};
"""
        cases = r"""
int main(void) {
   struct ir3_shader_variant base = {.info = {
      .loops=1, .instrs_count=512, .instrs_per_cat={[5]=2,[6]=5},
      .max_waves=20, .max_reg=11, .subgroup_size=64, .nops_count=140,
      .preamble_instrs_count=16, .sstall=24, .systall=45,
   }};
   assert(!try_loop_schedule(&base));
   base.has_schedule_choice = true;
   assert(try_loop_schedule(&base));
#define SKIP(field,value) do { struct ir3_shader_variant b=base; b.info.field=value; \
   assert(!try_loop_schedule(&b)); } while (0)
   SKIP(loops,0);
   SKIP(instrs_count,511);
   SKIP(instrs_per_cat[5],1);
   SKIP(max_waves,0);
   SKIP(max_waves,24);
   SKIP(stp_count,1);
   SKIP(ldp_count,1);

   struct ir3_shader_variant alt=base;
   alt.info.max_waves=22;
   alt.info.max_reg=10;
   alt.info.instrs_count=500;
   alt.info.systall=56;
   assert(prefer_loop_schedule(&base,&alt));
#define REJECT(field,value) do { struct ir3_shader_variant b=alt; b.field=value; \
   assert(!prefer_loop_schedule(&base,&b)); } while (0)
   REJECT(info.max_waves,20);
   REJECT(info.max_reg,11);
   REJECT(info.subgroup_size,32);
   REJECT(info.double_threadsize,1);
   REJECT(info.stp_count,1);
   REJECT(info.ldp_count,1);
   REJECT(pvtmem_size,4);
   REJECT(info.instrs_per_cat[5],3);
   REJECT(info.instrs_per_cat[6],6);
   REJECT(info.instrs_count,512);
   REJECT(info.nops_count,141);
   REJECT(info.preamble_instrs_count,17);
   REJECT(info.sstall,25);
   REJECT(info.systall,57);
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

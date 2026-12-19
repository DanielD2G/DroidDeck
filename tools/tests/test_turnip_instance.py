from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"


@unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
class InstanceTest(unittest.TestCase):
    def compile_and_run(self, code):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "check"
            subprocess.run(["c++", "-std=c++17", "-Wall", "-Werror", "-x", "c++", "-", "-o", exe],
                           check=True, input=code, text=True)
            subprocess.run([exe], check=True)

    def test_indirect_ubo_reserves_the_emitted_invalidation(self):
        patch = (ROOT / "turnip-indirect-params.patch").read_text()
        added = "\n".join(s[1:] for s in patch.splitlines() if s.startswith("+ "))
        self.compile_and_run("""
        #include <cassert>
        #include <cstdint>
        enum { A7XX, A8XX };
        struct Info { int chip; };
        struct Physical { Info *info; };
        struct Device { Physical *physical_device; };
        struct Cmd { Device *device; };
        #define SP_UPDATE_CNTL(chip, field) ((chip) == A8XX)
        #define tu_cs_emit_regs(dst, reg) do { assert(reg); emitted += 2; } while (0)
        int main() {
            Info info{};
            Physical physical{&info};
            Device device{&physical};
            Cmd buf{&device}, *cmd=&buf;
            for (unsigned mask=0; mask<32; mask++) {
                info.chip = (mask & 1) ? A8XX : A7XX;
                bool ir3_a850_draw_param_sysvals=mask & 2, indirect=mask & 4;
                bool need_ubo=mask & 8;
                unsigned offset=(mask & 16) ? 3 : 0;
                unsigned emitted=0;
        """ + added + """
                assert(vs_params_size==emitted && emitted==(mask==29 ? 2u : 0u));
            }
        }
        """)

    def test_invocation_sampling_excludes_conflicting_queries(self):
        patch = (ROOT / "turnip-invocations.patch").read_text()
        changes = "\n".join(s[1:] for s in patch.splitlines() if s.startswith("+"))
        start = changes.index("static bool\ntu_sample_invocations(")
        guard = changes[start:changes.index("\n}", start) + 2]
        self.assertIn("CHIP == A8XX && tu_sample_invocations(cmd)", changes)
        self.assertEqual(changes.count("app_stat_queries++"), 1)
        self.assertEqual(changes.count("app_stat_queries--"), 1)
        self.compile_and_run("""
        #include <cassert>
        enum { U_TRACE_TYPE_PRINT=1, U_TRACE_TYPE_INDIRECTS=2, TU_GPU_TRACEPOINT_DRAW=4,
               VK_COMMAND_BUFFER_LEVEL_PRIMARY=0, VK_COMMAND_BUFFER_USAGE_SIMULTANEOUS_USE_BIT=1 };
        #define p_atomic_read_relaxed(p) (*(p))
        #define TU_DEBUG(x) sysmem
        bool sysmem;
        unsigned tu_gpu_tracepoint;
        struct Context { unsigned enabled_traces; };
        struct Instance { struct { struct { bool allow_concurrent_binning; } perf; } drirc; };
        struct Physical { Instance *instance; };
        struct Device { Physical *physical_device; };
        struct tu_cmd_buffer {
            struct { Context *utctx; } rp_trace;
            struct { unsigned level; } vk;
            struct { unsigned app_stat_queries, prim_counters_running; } state;
            unsigned usage_flags;
            Device *device;
        };
        """ + guard + """
        int main() {
            Instance instance{};
            Physical physical{&instance};
            Device device{&physical};
            Context context{};
            tu_cmd_buffer cmd{};
            cmd.device=&device;
            cmd.rp_trace.utctx=&context;
            for (unsigned flags=0; flags<512; flags++) {
                context.enabled_traces=flags & 3;
                tu_gpu_tracepoint=flags & 4;
                sysmem=flags & 8;
                instance.drirc.perf.allow_concurrent_binning=flags & 16;
                cmd.vk.level=(flags>>5) & 1;
                cmd.usage_flags=(flags>>6) & 1;
                cmd.state.app_stat_queries=flags & 128;
                cmd.state.prim_counters_running=flags & 256;
                assert(tu_sample_invocations(&cmd)==(flags==15));
            }
        }
        """)

    def test_reuse_only_within_bound_graphics_pipeline(self):
        patch = (ROOT / "turnip-reuse.patch").read_text()
        helper = patch.split("@@", 2)[2].split("@@", 1)[0]
        select = "\n".join(line[1:] for line in helper.splitlines() if line.startswith("+"))
        self.assertEqual(patch.count("+   tu_select_instance_variant(cmd, false);"), 9)
        self.assertEqual(patch.count("tu_select_instance_variant(cmd, true);"), 1)
        self.assertIn("const bool enabled = !TU_DEBUG(NO_UNIFORM_INSTANCE);", patch)
        self.compile_and_run("""
        #include <cassert>
        enum { VK_PIPELINE_BIND_POINT_GRAPHICS };
        struct tu_pipeline { tu_pipeline *uniform_instance; int program; };
        struct tu_cmd_buffer {
            struct { tu_pipeline *instance_root; int *program; } state;
            unsigned binds;
        };
        #define tu_cmd_buffer_to_handle(cmd) (cmd)
        #define tu_pipeline_to_handle(pipeline) (pipeline)
        void tu_CmdBindPipeline(tu_cmd_buffer *cmd, int, tu_pipeline *p) {
            cmd->state.instance_root=p->uniform_instance ? p : nullptr;
            cmd->state.program=&p->program;
            ++cmd->binds;
        }
        """ + select + """
        int main() {
            tu_pipeline a{}, b{}, plain{}, x{&a,0}, y{&b,0};
            for (unsigned sequence=0; sequence<15625; ++sequence) {
                tu_cmd_buffer cmd{};
                tu_pipeline *app=&plain, *bound=&plain;
                unsigned expected=0;
                tu_CmdBindPipeline(&cmd,0,app);
                unsigned word=sequence;
                for (int i=0; i<6; ++i, word/=5) {
                    unsigned action=word%5;
                    if (action<3) {
                        bound=app=action==0 ? &plain : action==1 ? &x : &y;
                        tu_CmdBindPipeline(&cmd,0,app);
                        expected++;
                    } else {
                        auto *p=action==4 && app->uniform_instance ? app->uniform_instance : app;
                        expected+=bound!=p;
                        bound=p;
                        tu_select_instance_variant(&cmd, action==4);
                    }
                    assert(cmd.binds==1+expected && cmd.state.program==&bound->program);
                    assert(cmd.state.instance_root==(app==&plain ? nullptr : app));
                }
            }
        }
        """)

    def test_draw_packets_and_fallbacks(self):
        self.check_draw_packets(reuse=False)

    def test_reused_draw_packets_and_runtime_bypass(self):
        self.check_draw_packets(reuse=True)

    def check_draw_packets(self, *, reuse):
        patch = (ROOT / "turnip-instance.patch").read_text()
        start = patch.index("+   struct tu_pipeline *root = cmd->state.instance_root;")
        section = patch[start:].split("--- a/", 1)[0]
        draw = "\n".join(s[1:] for s in section.splitlines() if s.startswith("+"))
        select = ""
        if reuse:
            hunks = (ROOT / "turnip-reuse.patch").read_text().split("@@")[2::2]
            select = "\n".join(s[1:] for s in hunks[0].splitlines() if s.startswith("+"))
            change, = (h for h in hunks if "+      const bool enabled" in h)
            lines = change.split("    tu6_emit_vs_params(cmd, NULL, 0,", 1)[0].splitlines()
            old = "\n".join(s[1:] for s in lines if s.startswith((" ", "-")))
            new = "\n".join(s[1:] for s in lines if s.startswith((" ", "+")))
            self.assertTrue(draw.endswith(old))
            draw = draw.removesuffix(old) + new
        code = """
        #include <cassert>
        #include <cstddef>
        #include <cstdint>
        #include <vector>
        enum { VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST = 1, VK_PIPELINE_BIND_POINT_GRAPHICS, CHIP,
               TU_CMD_DIRTY_VS_PARAMS, TU_DRAW_STATE_VS_PARAMS, CP_SET_DRAW_STATE,
               CP_DRAW_INDX_OFFSET, DI_SRC_SEL_DMA };
        struct tu_pipeline { tu_pipeline *uniform_instance; int program; } single{}, base{&single,0};
        struct Device { bool split_indexed_draws; } dev;
        struct tu_cmd_buffer {
            Device *device;
            struct {
                tu_pipeline *instance_root;
                int *program;
                bool sw_multiview;
                uint32_t dirty, vs_params;
                uint64_t index_va;
                uint32_t max_index_count;
            } state;
            struct { struct { struct {
                int primitive_topology;
                bool primitive_restart_enable;
            } ia; } dynamic_graphics_state; } vk;
        };
        using Cmd = tu_cmd_buffer;
        constexpr bool STARTUP = false;
        bool NO_UNIFORM_INSTANCE;
        #define TU_DEBUG(x) (x)
        #define tu_cmd_buffer_to_handle(c) (c)
        #define p_atomic_read_relaxed(p) (*(p))
        #define p_atomic_cmpxchg(p, a, b) (*(p))
        #define mesa_logi(...) ((void)0)
        #define tu_pipeline_to_handle(p) (p)
        #define trace_end_draw(...) ++ends
        #define tu_draw_initiator(c, mode) mode
        #define tu_cs_emit(cs, value) words.push_back(value)
        #define tu_cs_emit_qw(cs, value) words.push_back(value)
        #define tu_cs_emit_pkt7(cs, op, n) words.push_back(op)
        #define tu_cs_emit_draw_state(cs, tag, arg) words.push_back(tag)
        std::vector<uint64_t> words;
        std::vector<tu_pipeline *> binds;
        unsigned starts, ends, params;
        void tu_CmdBindPipeline(Cmd *c, int, tu_pipeline *p) {
            binds.push_back(p);
            c->state.instance_root = p->uniform_instance ? p : nullptr;
            c->state.program = &p->program;
        }
        """ + select + """
        void tu6_emit_vs_params(Cmd *c, void *, uint32_t id, int32_t offset, uint32_t first) {
            assert(first == 17 && id == first + params && offset == -3);
            c->state.dirty |= TU_CMD_DIRTY_VS_PARAMS;
            params++;
        }
        template<int> void tu6_draw_common(Cmd *c, void *, bool indexed, unsigned) {
            assert(indexed);
            c->state.dirty = 0;
            starts++;
        }
        void submit(Cmd *cmd, uint32_t indexCount, uint32_t instanceCount) {
            [[maybe_unused]] auto commandBuffer = cmd;
            void *cs = nullptr;
            uint32_t firstIndex=11, firstInstance=17;
            int32_t vertexOffset=-3;
        """ + draw + """
        }
        void check(unsigned n, unsigned count, unsigned exclude, bool accept) {
            Cmd c{};
            dev.split_indexed_draws = exclude==1;
            c.device = &dev;
            c.state.sw_multiview = exclude==2;
            c.state.instance_root = exclude==3 ? nullptr : &base;
            c.state.program = &base.program;
            c.vk.dynamic_graphics_state.ia.primitive_topology = exclude==4 ? 2 : 1;
            c.vk.dynamic_graphics_state.ia.primitive_restart_enable = exclude==5;
            c.state.max_index_count = 65535;
            c.state.index_va = 0x1abcdef00ULL;
            starts=ends=params=0;
            words.clear(); binds.clear();
            submit(&c,count,n);
            if (!accept) {
                assert(!starts && !ends && !params && words.empty() && binds.empty());
                return;
            }
            assert(starts==1 && ends==1 && params==n && !c.state.dirty);
            assert(binds.size()==(REUSE ? 1u : 2u) && binds[0]==&single);
            assert(c.state.program==(REUSE ? &single.program : &base.program));
            if (!REUSE) assert(binds[1]==&base);
            assert(c.state.instance_root==&base);
            std::vector<uint64_t> expected;
            for(unsigned i=0;i<n;i++) {
                if (i) expected.insert(expected.end(),{CP_SET_DRAW_STATE,TU_DRAW_STATE_VS_PARAMS});
                expected.insert(expected.end(),{CP_DRAW_INDX_OFFSET,DI_SRC_SEL_DMA,1,count,11,0x1abcdef00ULL,65535});
            }
            assert(expected==words);
            if (REUSE) {
                words.clear();
                starts=ends=params=0;
                submit(&c,count,n);
                assert(binds.size()==1 && c.state.program==&single.program);
                assert(expected==words && starts==1 && ends==1 && params==n);
                words.clear();
                starts=ends=params=0;
                NO_UNIFORM_INSTANCE=true;
                submit(&c,count,n);
                submit(&c,count,n);
                assert(!starts && !ends && !params && words.empty());
                assert(binds.size()==2 && binds.back()==&base && c.state.program==&base.program);
                NO_UNIFORM_INSTANCE=false;
                submit(&c,count,n);
                assert(expected==words && binds.size()==3 && binds.back()==&single);
                words.clear();
                starts=ends=params=0;
                submit(&c,511,n);
                assert(!starts && !ends && !params && words.empty());
                assert(binds.size()==4 && binds.back()==&base && c.state.program==&base.program);
            }
        }
        int main() {
            for (unsigned n=0;n<=17;n++) for (unsigned count : {0u,511u,512u,2047u,2048u,3072u})
                for (unsigned mask=0;mask<=5;mask++)
                    check(n,count,mask,!mask && n && ((count>=512 && n<=4) || (count>=2048 && n<=16)));
        }
        """
        self.compile_and_run("#define REUSE " + str(int(reuse)) + "\n" + code)

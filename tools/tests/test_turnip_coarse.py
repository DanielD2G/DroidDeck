from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


PATCH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/turnip-coarse.patch"


class CoarseShadingTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("c++"), "requires C++ compiler")
    def test_eligibility_and_transitions(self):
        patched = "\n".join(line[1:] for line in PATCH.read_text().splitlines() if line.startswith(("+", " ")))
        start = patched.index("static bool\ntu_can_coarsen_depth_pass")
        policy = patched[start:patched.index("\n}", start) + 2]
        source = """
#include <cassert>
enum {
    MESA_SHADER_FRAGMENT, VK_SAMPLE_COUNT_1_BIT,
    VK_FRAGMENT_SHADING_RATE_COMBINER_OP_KEEP_KHR = 0, VK_ATTACHMENT_UNUSED = -1
};
struct Shader {
    bool empty, sample_shading, reads_smask, fb_read;
    bool has_no_ds_effects, has_no_side_effects;
};
struct FS {
    Shader *variant;
    struct { bool reads_subpass_input; } fs;
};
struct Subpass {
    struct { int attachment; } depth_stencil_attachment;
    unsigned color_count, samples, input_count;
    bool feedback_loop_color, feedback_loop_ds, raster_order_attachment_access;
    int fsr_attachment;
};
struct Program { bool reads_shading_rate, writes_shading_rate; };
struct Dyn {
    struct { struct { int width, height; } fragment_size; int combiner_ops[2]; } fsr;
    struct { bool alpha_to_coverage_enable; } ms;
    struct {
        bool logic_op_enable;
        unsigned attachment_count, color_write_enables;
        struct { unsigned write_mask; bool blend_enable; } attachments[2];
    } cb;
};
struct tu_cmd_buffer {
    struct { FS *shaders[1]; Subpass *subpass; bool has_fdm; Program *program; } state;
    struct { Dyn dynamic_graphics_state; } vk;
    Subpass dynamic_subpasses[2];
};
""" + policy + """
int main() {
    Shader v = {};
    v.has_no_ds_effects = v.has_no_side_effects = true;
    FS fs{&v, {}};
    Subpass pass{};
    pass.samples = VK_SAMPLE_COUNT_1_BIT;
    pass.color_count = 2;
    pass.fsr_attachment = VK_ATTACHMENT_UNUSED;
    Program program{};
    tu_cmd_buffer cmd{};
    cmd.state = {{&fs}, &pass, false, &program};
    auto &d = cmd.vk.dynamic_graphics_state;
    d.fsr.fragment_size = {1, 1};
    d.cb.attachment_count = 2;
    d.cb.color_write_enables = 3;
    d.cb.attachments[0].write_mask = 15;
    d.cb.attachments[1].write_mask = 1;
    auto allowed = [&]() { return tu_can_coarsen_depth_pass(&cmd); };
    assert(allowed());
#define REJECT(field, value) do { auto prev = field; field = value; assert(!allowed()); \\
    field = prev; assert(allowed()); } while (0)
    REJECT(cmd.state.shaders[0], nullptr);
    REJECT(fs.variant, nullptr);
    REJECT(cmd.state.has_fdm, true);
    REJECT(cmd.state.subpass, nullptr);
    REJECT(pass.depth_stencil_attachment.attachment, VK_ATTACHMENT_UNUSED);
    REJECT(pass.color_count, 0);
    REJECT(pass.samples, 4);
    REJECT(pass.input_count, 1);
    cmd.dynamic_subpasses[0] = pass;
    cmd.dynamic_subpasses[0].input_count = pass.color_count + 1;
    cmd.dynamic_subpasses[1] = cmd.dynamic_subpasses[0];
    cmd.state.subpass = &cmd.dynamic_subpasses[0];
    assert(allowed());
    REJECT(fs.fs.reads_subpass_input, true);
    REJECT(cmd.state.subpass, &cmd.dynamic_subpasses[1]);
    cmd.state.subpass = &pass;
    REJECT(pass.feedback_loop_color, true);
    REJECT(pass.feedback_loop_ds, true);
    REJECT(pass.raster_order_attachment_access, true);
    REJECT(pass.fsr_attachment, 1);
    REJECT(program.reads_shading_rate, true);
    REJECT(program.writes_shading_rate, true);
    REJECT(d.fsr.fragment_size.height, 2);
    REJECT(d.fsr.fragment_size.width, 2);
    REJECT(d.fsr.combiner_ops[0], 1);
    REJECT(d.fsr.combiner_ops[1], 1);
    REJECT(v.empty, true);
    REJECT(v.sample_shading, true);
    REJECT(v.reads_smask, true);
    REJECT(v.fb_read, true);
    REJECT(v.has_no_ds_effects, false);
    REJECT(v.has_no_side_effects, false);
    REJECT(d.ms.alpha_to_coverage_enable, true);
    REJECT(d.cb.logic_op_enable, true);
    REJECT(d.cb.color_write_enables, 0);
    REJECT(d.cb.attachments[1].blend_enable, true);
    d.cb.attachments[1].blend_enable = true;
    d.cb.attachments[1].write_mask = 0;
    assert(allowed());
    REJECT(d.cb.attachments[0].write_mask, 0);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "coarse"
            subprocess.run(["c++", "-std=c++17", "-Werror", "-Wall", "-x", "c++", "-", "-o", binary],
                           input=source, check=True, text=True)
            subprocess.run([binary], check=True)

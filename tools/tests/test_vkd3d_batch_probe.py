from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


directory = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip"
probe = runpy.run_path(str(directory / "batch_probe.py"))


class BatchProbeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "capture"
        probe["create"](self.path)

    def test_mapping_and_selection(self):
        self.assertEqual(1048608, self.path.stat().st_size)
        with self.assertRaises(FileExistsError):
            probe["create"](self.path)
        with self.assertRaises(ValueError):
            probe["select"](self.path, 3, 16)
        with self.path.open("r+b") as file:
            file.write(probe["HEADER"].pack(2, 149, 512, 1, 32))
        probe["select"](self.path, 5, 128)
        with self.path.open("rb") as file:
            self.assertEqual(
                dict(mode=5, count=149, threshold=128, ready=True, rateBinds=32),
                probe["header"](file),
            )
        for bad in [(0, 16), (12, 16), (3, 0), (5, 2**32)]:
            with self.assertRaises(ValueError):
                probe["select"](self.path, *bad)

    def test_wrap_and_return_to_control(self):
        count = probe["COUNT"]
        batch = probe["BATCH"]
        with self.path.open("r+b") as file:
            file.write(probe["HEADER"].pack(2, count + 1, 16, 1, 0))
            file.write(batch.pack(100, 4000000, 3, 80, 2, 2, 4, 25))
            file.write(batch.pack(1, 800000, 1, 0, 2, 2, 4, 1))
            file.write(batch.pack(90, 2000000, 80, 3, 3, 5, 4, 20) * (count - 2))
        result = probe["summarize"](self.path)
        self.assertEqual(1, result["overwritten"])
        self.assertEqual([2, 5, 2], [run["mode"] for run in result["runs"]])
        self.assertEqual({3: count - 2}, result["runs"][1]["depth"])
        self.assertEqual(4, result["runs"][-1]["waitP95Ms"])

    def test_reject_partial_ring(self):
        with self.path.open("r+b") as file:
            file.write(probe["HEADER"].pack(2, 1, 16, 1, 0))
        with self.assertRaises(ValueError):
            probe["summarize"](self.path)
        self.path.write_bytes(b"")
        with self.assertRaises(ValueError):
            probe["select"](self.path, 2, 16)

    @unittest.skipUnless(shutil.which("cc"), "requires a host C compiler")
    def test_published_timeline_waits(self):
        patch = (directory / "turnip-batch-probe.patch").read_text()
        code = "\n".join(
            line[1:] for line in patch.splitlines() if line.startswith(("+", " "))
        )
        start = code.index("struct dd_batch {")
        declarations = code[start : code.index("static void dd_open(", start)]
        start = code.index("static void d3d12_command_queue_interleave_batches(")
        policy = code[start : code.index("\n}", start) + 2]
        start = code.index("static void dd_deferred_rate(")
        rates = code[start : code.index("\n}", start) + 2]
        harness = (
            PREAMBLE
            + declarations
            + STUB
            + policy
            + RATE_TYPES
            + rates
            + RATE_CASES
            + CASES
        )
        binary = self.path.parent / "scheduler"
        subprocess.run(
            [
                "cc",
                "-x",
                "c",
                "-std=c11",
                "-Wall",
                "-Werror",
                "-pthread",
                "-",
                "-o",
                str(binary),
            ],
            input=harness,
            text=True,
            check=True,
        )
        subprocess.run([binary], check=True, timeout=10)


PREAMBLE = r"""
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
struct d3d12_command_queue {
    uint64_t prior_batch_timeline, dd_older, dd_previous_cost, last_submission_timeline_value;
};
struct d3d12_command_queue_submission_execute {
    unsigned cmd_count;
    unsigned cmd_cost[2];
};
static uint64_t wait_value;
static uint64_t vkd3d_get_current_time_ns(void) { return 1; }
static void d3d12_command_queue_wait_staggered_submission(struct d3d12_command_queue *q,
                                                          uint64_t value) {
    assert(value <= q->last_submission_timeline_value && value && !wait_value);
    wait_value = value;
}
"""

STUB = r"""
static void dd_open(void) {}
"""

CASES = r"""
int main(void) {
    check_rates();
    static struct dd_probe p;
    struct d3d12_command_queue q = {0};
    struct d3d12_command_queue_submission_execute e = {2, {4, 1}};
    _Static_assert(sizeof(p) == 1048608, "layout");
    dd_probe = &p;
    p.threshold = 16;
    for (unsigned i = 0; i < 50000; i++) {
        p.mode = 1 + (i % 11);
        q.last_submission_timeline_value = i + 10;
        e.cmd_cost[0] = i % 27;
        const unsigned last = q.dd_previous_cost;
        const unsigned heavy = e.cmd_cost[0] + 1 >= 16;
        unsigned depths[] = {2,
                             1,
                             2,
                             3,
                             heavy ? 1 : 2,
                             heavy ? 2 : 3,
                             last >= 16 ? 2 : 3,
                             heavy && last >= 16 ? 1 : 2,
                             heavy ? 1 : 3,
                             2,
                             2,
                             2};
        unsigned depth = depths[p.mode];
        uint64_t expect = depth == 1   ? q.last_submission_timeline_value
                          : depth == 2 ? q.prior_batch_timeline
                                       : q.dd_older;
        wait_value = 0;
        d3d12_command_queue_interleave_batches(&q, true, &e);
        assert(wait_value == expect && p.batches[i % 16384].timeline == expect);
        assert(p.batches[i % 16384].depth == depth);
        if (!(i % 19)) {
            d3d12_command_queue_interleave_batches(&q, false, &e);
            assert(!q.prior_batch_timeline && !q.dd_older && !q.dd_previous_cost);
        }
    }
    assert(p.write == 50000);
}
"""

RATE_TYPES = r"""
typedef struct {
    unsigned width, height;
} VkExtent2D;
enum {
    VK_DRIVER_ID_MESA_TURNIP = 18,
    VK_FRAGMENT_SHADING_RATE_COMBINER_OP_KEEP_KHR = 0,
    VK_SAMPLE_COUNT_1_BIT = 1,
    VKD3D_SHADER_META_FLAG_EXPORTS_SAMPLE_MASK = 1,
    VKD3D_SHADER_META_FLAG_USES_DEPTH_STENCIL_WRITE = 2,
    VKD3D_SHADER_META_FLAG_USES_SAMPLE_RATE_SHADING = 4,
    VKD3D_SHADER_META_FLAG_USES_RASTERIZER_ORDERED_VIEWS = 8,
    VKD3D_SHADER_META_FLAG_FEEDBACK_LOOP = 16
};
struct d3d12_graphics_pipeline_state {
    struct {
        bool depthTestEnable;
    } ds_desc;
    struct {
        bool logicOpEnable;
    } blend_desc;
    struct {
        unsigned rasterizationSamples;
        bool alphaToCoverageEnable, sampleShadingEnable;
    } ms_desc;
    struct {
        bool blendEnable;
    } blend_attachments[2];
    struct {
        struct {
            unsigned flags;
        } meta;
    } code[2];
    unsigned rt_count, sample_mask, stage_count;
};
struct pipeline {
    struct d3d12_graphics_pipeline_state graphics;
};
struct device {
    struct {
        struct {
            int driverID;
        } vulkan_1_2_properties;
    } device_info;
};
struct d3d12_command_list {
    struct device *device;
    struct pipeline *state;
    struct {
        struct {
            unsigned combiner_ops[2];
        } fragment_shading_rate;
    } dynamic_state;
    bool vrs_image, depth;
};
#define d3d12_command_list_has_depth_stencil_view(list) ((list)->depth)
"""

RATE_CASES = r"""
static void check_rates(void) {
    static struct dd_probe probe;
    struct pipeline pipeline = {.graphics = {.rt_count = 2,
                                             .stage_count = 2,
                                             .sample_mask = 1,
                                             .ms_desc.rasterizationSamples = 1,
                                             .ds_desc.depthTestEnable = true}};
    struct device device = {.device_info.vulkan_1_2_properties.driverID = VK_DRIVER_ID_MESA_TURNIP};
    struct d3d12_command_list list = {.device = &device, .state = &pipeline, .depth = true};
    dd_probe = &probe;
    for (unsigned mode = 1; mode <= 11; ++mode) {
        probe.mode = mode;
        VkExtent2D size = {1, 1};
        dd_deferred_rate(&list, &size);
        assert(size.width == ((mode == 9 || mode == 10) ? 2 : 1));
        assert(size.height == ((mode == 9 || mode == 11) ? 2 : 1));
    }
    probe.mode = 9;
    for (int i = 0; i < 16; ++i) {
        struct pipeline p = pipeline;
        struct device d = device;
        struct d3d12_command_list l = list;
        l.state = &p;
        l.device = &d;
        VkExtent2D size = {1, 1};
        switch (i) {
        case 0:
            l.depth = false;
            break;
        case 1:
            l.vrs_image = true;
            break;
        case 2:
            p.graphics.rt_count = 1;
            break;
        case 3:
            p.graphics.blend_attachments[1].blendEnable = true;
            break;
        case 4:
            p.graphics.ms_desc.rasterizationSamples = 4;
            break;
        case 5:
            p.graphics.ds_desc.depthTestEnable = false;
            break;
        case 6:
            d.device_info.vulkan_1_2_properties.driverID = 0;
            break;
        case 7:
            l.dynamic_state.fragment_shading_rate.combiner_ops[1] = 1;
            break;
        case 8:
            p.graphics.ms_desc.alphaToCoverageEnable = true;
            break;
        case 9:
            p.graphics.ms_desc.sampleShadingEnable = true;
            break;
        case 10:
            size.width = 2;
            break;
        default:
            p.graphics.code[1].meta.flags = 1u << (i - 11);
        }
        VkExtent2D expected = size;
        dd_deferred_rate(&l, &size);
        assert(size.width == expected.width && size.height == expected.height);
    }
    assert(probe.coarse == 3);
}
"""

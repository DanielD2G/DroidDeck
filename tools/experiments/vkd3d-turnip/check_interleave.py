"""Exercise VKD3D's patched scheduling functions with deterministic queue activity."""

from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


PRELUDE = r"""
#include <assert.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

enum {
    VK_DRIVER_ID_MESA_TURNIP = 18,
    VK_QUEUE_GRAPHICS_BIT = 1,
    VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO = 1,
    D3D12_COMMAND_LIST_TYPE_DIRECT = 0,
    D3D12_COMMAND_LIST_TYPE_COMPUTE = 2,
    D3D12_COMMAND_LIST_TYPE_COPY = 3
};
typedef int VkResult;
typedef struct {
    int sType, semaphoreCount;
    const uint64_t *pSemaphores, *pValues;
} VkSemaphoreWaitInfo;
struct vkd3d_vk_device_procs { int unused; };
struct d3d12_device {
    struct vkd3d_vk_device_procs vk_procs;
    struct { struct { int driverID; } vulkan_1_2_properties; } device_info;
    struct { bool tiler_suspend_resume; } workarounds;
    int vk_device;
};
struct vkd3d_queue {
    pthread_mutex_t command_queue_mutex;
    unsigned command_queue_count, vk_queue_flags;
    struct d3d12_command_queue *command_queues[3];
    uint64_t submission_timeline;
    _Atomic uint64_t last_compute_timeline;
};
struct d3d12_command_queue {
    struct d3d12_device *device;
    struct vkd3d_queue *vkd3d_queue;
    struct { int Type, Priority; } desc;
    _Atomic uint64_t last_submission_time_ns, last_compute_batch_time_ns;
    uint64_t last_submission_timeline_value, prior_batch_timeline;
};
static uint64_t now = 2000000000, waited;
static bool disabled;
static struct vkd3d_queue physical = {
    .command_queue_mutex = PTHREAD_MUTEX_INITIALIZER,
    .vk_queue_flags = VK_QUEUE_GRAPHICS_BIT,
    .submission_timeline = 71
};
#define vkd3d_atomic_uint64_load_explicit atomic_load_explicit
#define vkd3d_atomic_uint64_store_explicit atomic_store_explicit
#define vkd3d_memory_order_relaxed memory_order_relaxed
static uint64_t vkd3d_get_current_time_ns(void) { return now; }
#define VKD3D_CONFIG_FLAG_IS_SET(flag) disabled
#define max(a,b) ((a) > (b) ? (a) : (b))
#define VK_CALL(expr) ((void)vk_procs, expr)
#define ERR(...) assert(false)
static int vkWaitSemaphores(int device, VkSemaphoreWaitInfo *info, uint64_t timeout) {
    assert(device == 5 && timeout == UINT64_MAX && info->semaphoreCount == 1);
    assert(info->sType == VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO);
    assert(info->pSemaphores == &physical.submission_timeline);
    assert(!pthread_mutex_trylock(&physical.command_queue_mutex));
    assert(!pthread_mutex_unlock(&physical.command_queue_mutex));
    assert(!waited && *info->pValues);
    waited = *info->pValues;
    return 0;
}
"""

CASES = r"""
int main(void) {
    struct d3d12_device device = {.vk_device = 5};
    device.workarounds.tiler_suspend_resume = true;
    device.device_info.vulkan_1_2_properties.driverID = VK_DRIVER_ID_MESA_TURNIP;
    struct d3d12_command_queue direct = {
        .device = &device, .vkd3d_queue = &physical,
        .desc = {D3D12_COMMAND_LIST_TYPE_DIRECT, 0}
    };
    struct d3d12_command_queue peer = {
        .device = &device, .vkd3d_queue = &physical,
        .desc = {D3D12_COMMAND_LIST_TYPE_COPY, 100}
    };
    physical.command_queues[0] = &direct;
    physical.command_queues[1] = &peer;
    physical.command_queue_count = 1;
    assert(!needs(&direct));
    physical.command_queue_count = 2;
    assert(!needs(&peer) && !needs(&direct));
    peer.desc.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    assert(!needs(&peer) && !needs(&direct));

    assert(!d3d12_command_queue_needs_cpu_waits(&direct));
    assert(!d3d12_command_queue_needs_cpu_waits(&peer));
    peer.desc.Type = D3D12_COMMAND_LIST_TYPE_COMPUTE;
    assert(!peer.last_submission_time_ns);
    now = 1;
    assert(!needs(&direct));
    now = 2000000000;
    assert(!needs(&direct));
    assert(!needs(&peer) && needs(&direct));
    assert(!d3d12_command_queue_needs_cpu_waits(&direct));
    physical.vk_queue_flags = 0;
    assert(!d3d12_command_queue_needs_cpu_waits(&direct));
    physical.vk_queue_flags = VK_QUEUE_GRAPHICS_BIT;
    direct.desc.Priority = 200;
    assert(needs(&direct));
    for (uint64_t i = 0; i < 10000; ++i) {
        direct.last_submission_timeline_value = i * 7;
        waited = 0;
        submit(&direct);
        assert(waited == (i < 2 ? 0 : (i - 1) * 7));
    }
    waited = 0;
    physical.last_compute_timeline = direct.last_submission_timeline_value + 1;
    submit(&direct);
    assert(waited == direct.last_submission_timeline_value);
    direct.last_submission_timeline_value += 3;
    waited = 0;
    physical.last_compute_timeline = direct.last_submission_timeline_value + 2;
    submit(&direct);
    assert(waited == direct.last_submission_timeline_value - 3);
    direct.last_submission_timeline_value += 4;
    waited = 0;
    submit(&direct);
    assert(waited == direct.last_submission_timeline_value - 4);
    waited = 0;
    now += VKD3D_QUEUE_INACTIVE_THRESHOLD_NS - 1;
    assert(needs(&direct));
    ++now;
    assert(!needs(&direct));
    submit(&direct);
    assert(!waited && !direct.prior_batch_timeline);
    assert(!needs(&peer) && needs(&direct));
    submit(&direct);
    assert(!waited && direct.prior_batch_timeline);
    disabled = true;
    submit(&direct);
    assert(!waited && !direct.prior_batch_timeline && !needs(&direct));
    disabled = false;
    device.device_info.vulkan_1_2_properties.driverID = 1;
    assert(!needs(&direct));
    device.workarounds.tiler_suspend_resume = false;
    assert(!needs(&direct));
    assert(needs(&peer) && needs(&direct));
    peer.desc.Type = D3D12_COMMAND_LIST_TYPE_DIRECT;
    assert(!needs(&direct) && needs(&peer));
    assert(d3d12_command_queue_needs_cpu_waits(&direct));
    return 0;
}
"""


def check(source, patch):
    with TemporaryDirectory() as tmp:
        lib = Path(tmp, "libs/vkd3d")
        lib.mkdir(parents=True)
        for name in ("command.c", "vkd3d_private.h"):
            shutil.copyfile(source / "libs/vkd3d" / name, lib / name)
        subprocess.run(["git", "apply", str(patch.resolve())], cwd=tmp, check=True)
        command = (lib / "command.c").read_text()
        header = (lib / "vkd3d_private.h").read_text()
        threshold = re.search(
            r"^#define VKD3D_QUEUE_INACTIVE_THRESHOLD_NS .*", header, re.M
        ).group()
        begin = command.index(
            "static void d3d12_command_queue_wait_staggered_submission("
        )
        end = command.index("static void d3d12_command_queue_execute(", begin)
        hook = command.index("stagger_submissions = d3d12_command_queue_needs_", end)
        acquire = command.index("if (!(vk_queue = vkd3d_queue_acquire(", end)
        if hook > acquire:
            raise ValueError("Scheduling must precede physical queue acquisition")
        wrapper = (
            "#define needs d3d12_command_queue_needs_staggered_submissions\n"
            "static void submit(struct d3d12_command_queue *command_queue) {\n"
            "bool stagger_submissions;\n"
            + command[hook:acquire]
            + "assert(!stagger_submissions);\n}"
        )
        cpu = command.index("static bool d3d12_command_queue_needs_cpu_waits(")
        cpu_end = command.index("\n}", cpu) + 2
        test = "\n".join(
            [
                PRELUDE,
                threshold,
                command[cpu:cpu_end],
                command[begin:end],
                wrapper,
                CASES,
            ]
        )
        subprocess.run(
            [
                "cc",
                "-std=c11",
                "-pthread",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-fsanitize=address,undefined",
                "-x",
                "c",
                "-",
                "-o",
                "test",
            ],
            cwd=tmp,
            input=test,
            text=True,
            check=True,
        )
        subprocess.run(["./test"], cwd=tmp, check=True)


if __name__ == "__main__":
    check(Path(sys.argv[1]), Path(sys.argv[2]))

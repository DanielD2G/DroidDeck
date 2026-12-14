"""Compile the real fence-worker functions with simulated Vulkan waits and callbacks."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

prefix = r"""

#include <assert.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef int VkResult;
enum {
    VK_SUCCESS = 0,
    VK_TIMEOUT = 2,
    VK_ERROR_DEVICE_LOST = -4,
    VK_STRUCTURE_TYPE_SEMAPHORE_WAIT_INFO = 5,
    VK_DRIVER_ID_MESA_TURNIP = 18
};
struct vkd3d_vk_device_procs {
    int placeholder;
};
struct d3d12_device {
    struct vkd3d_vk_device_procs vk_procs;
    struct {
        struct {
            int driverID;
        } vulkan_1_2_properties;
        struct {
            bool deviceFaultReportMasked;
        } fault_features;
    } device_info;
    int vk_device;
};
struct vkd3d_queue {
    uint64_t submission_timeline;
    _Atomic(uint64_t) cpu_observed_timeline_value;
};
struct d3d12_command_queue {
    struct vkd3d_queue *vkd3d_queue;
};
struct vkd3d_fence_worker {
    struct d3d12_device *device;
    struct d3d12_command_queue *queue;
};
struct vkd3d_waiting_fence {
    struct {
        uint64_t vk_semaphore, vk_semaphore_value;
    } fence_info;
};
typedef struct {
    int sType, semaphoreCount;
    const uint64_t *pSemaphores, *pValues;
} VkSemaphoreWaitInfo;
#define vkd3d_atomic_uint64_load_explicit atomic_load_explicit
#define vkd3d_memory_order_release memory_order_release
#define vkd3d_memory_order_acquire memory_order_acquire
#define vkd3d_memory_order_relaxed memory_order_relaxed
static uint64_t vkd3d_atomic_uint64_compare_exchange(_Atomic(uint64_t) *p, uint64_t old, uint64_t value,
                                                     memory_order a, memory_order b) {
    atomic_compare_exchange_strong_explicit(p, &old, value, a, b);
    return old;
}
static unsigned calls, successes, failures, debug_polls, checks;
static int rc;
static bool FAULT, BREADCRUMBS;
#define VK_CALL(x) ((void)vk_procs, (x))
#define TRACE(...) ((void)0)
#define ERR(...) ((void)0)
#define VKD3D_CONFIG_FLAG_IS_SET(x) (x)
#define VKD3D_DEVICE_REPORT_FAULT_AND_BREADCRUMB_IF(d, c, r) assert(c)
#define vkd3d_shader_debug_ring_kick(...) ((void)0)
#define vkd3d_descriptor_debug_kick_qa_check(...) ((void)0)
#define d3d12_device_poll_device_faults(...) (++debug_polls)
#define vkd3d_waiting_fence_complete_submissions(d, w, f, b) ((b) ? ++successes : ++failures)
static VkResult vkWaitSemaphores(int device, const VkSemaphoreWaitInfo *info, uint64_t timeout) {
    assert(device == 1 && info->semaphoreCount == 1 && *info->pSemaphores && info->pValues);
    assert(timeout == ((FAULT || BREADCRUMBS) ? 5000000000ull : UINT64_MAX));
    ++calls;
    return rc;
}
"""
tests = r"""

static struct d3d12_device dev = {
    .vk_device = 1,
    .device_info = {.vulkan_1_2_properties = {VK_DRIVER_ID_MESA_TURNIP}, .fault_features = {true}}};
static struct vkd3d_queue a = {.submission_timeline = 1}, b = {.submission_timeline = 2};
static struct d3d12_command_queue q = {&a};
static struct vkd3d_fence_worker w = {&dev, &q};
static void step(uint64_t handle, uint64_t value, int result, int skip) {
    unsigned c = calls, s = successes, f = failures, p = debug_polls;
    struct vkd3d_waiting_fence item = {{handle, value}};
    rc = result;
    vkd3d_wait_for_gpu_timeline_semaphore(&w, &item);
    assert(successes == s + (result == VK_SUCCESS) && failures == f + (result != VK_SUCCESS));
    assert(calls == c + (handle != 0 && !(PATCHED && skip)));
    assert(debug_polls == p + (handle && result == VK_SUCCESS));
    ++checks;
}
int main(void) {
    step(0, 0, 0, 0);
    step(1, 0, 0, 0);
    step(1, 7, 0, 0);
    step(1, 7, 0, 1);
    step(1, 6, 0, 1);
    step(2, 5, 0, 0);
    assert(a.cpu_observed_timeline_value == 7 && b.cpu_observed_timeline_value == 0);
    step(1, 8, VK_ERROR_DEVICE_LOST, 0);
    assert(a.cpu_observed_timeline_value == 7);
    step(1, 8, 0, 0);
    q.vkd3d_queue = &b;
    step(2, 7, 0, 0);
    step(1, 7, 0, 0);
    step(2, 7, 0, 1);
    BREADCRUMBS = true;
    step(2, 7, VK_TIMEOUT, 0);
    BREADCRUMBS = false;
    FAULT = true;
    step(2, 7, VK_TIMEOUT, 0);
    FAULT = false;
    dev.device_info.vulkan_1_2_properties.driverID = 42;
    step(2, 7, 0, 0);
    dev.device_info.vulkan_1_2_properties.driverID = VK_DRIVER_ID_MESA_TURNIP;
    q.vkd3d_queue = &a;
    step(1, 9, 0, 0);
    step(1, 9, 0, 1);
    assert(a.cpu_observed_timeline_value == 9 && b.cpu_observed_timeline_value == 7);
    printf("%s %u checks, %u Vulkan calls, %u successful callbacks, %u error callbacks\n",
           PATCHED ? "candidate" : "control", checks, calls, successes, failures);
}
"""


def check(text, folder, patched):
    def body(name):
        start = text.index("static void " + name + "(")
        return text[start : text.index("\n}", start) + 2] + "\n"

    code = (
        prefix
        + body("vkd3d_queue_update_observed_cpu_timeline")
        + body("vkd3d_wait_for_gpu_timeline_semaphore")
        + tests
    )
    target = folder / ("check" + str(patched))
    subprocess.run(
        [
            "clang",
            "-std=c11",
            "-D" + "PATCHED=" + str(patched),
            "-Wall",
            "-Werror",
            "-O2",
            "-fsanitize=undefined,address",
            "-x",
            "c",
            "-",
            "-o",
            str(target),
        ],
        input=code.encode(),
        check=True,
    )
    subprocess.run([target], check=True)


if __name__ == "__main__":
    patch = Path(__file__).resolve().with_name("observed.patch")
    source = Path(sys.argv[1]) / "libs/vkd3d/command.c"
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        candidate = folder / "command.c"
        candidate.write_bytes(source.read_bytes())
        subprocess.run(["patch", "-s", "-f", str(candidate), "-i", str(patch)], check=True, cwd=folder)
        check(source.read_text(), folder, 0)
        check(candidate.read_text(), folder, 1)

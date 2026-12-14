import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from test_vk_pending_completion import function


class FramegenRingLifetimeTest(unittest.TestCase):
    def test_ring_forgets_effect_sources_before_releasing_images(self):
        compiler = shutil.which(os.environ.get('CC', 'cc'))
        if not compiler:
            self.skipTest('A host C compiler is required')
        root = Path(__file__).resolve().parents[2]
        source = (root / 'app/src/main/cpp/waylandcomp/src/framegen_bridge.c').read_text()
        code = r'''
#include <assert.h>
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>
#include <stddef.h>
static int g_dev, g_engine_ok = 1, idle, waits, quarantine, failed_wait, forgotten[4], images, views, memory, engine;
enum { VKP_FG_ENGINE_ZEROFG = 2 };
static int g_engine_kind = 2, stops, idles, g_run_pending, g_planned, g_out_gens;
static int64_t clock_ns, g_zero_idle_since, g_completion_issue;
static _Atomic int g_armed = 1, g_kind = 2;
static int64_t now_ns(void) { return clock_ns; }
static void fge_idle(void) { idles++; }
static void fge_stop(void) { assert(engine == 1); stops++; }
static uint32_t g_ring_n = 3;
static struct { int img, view, mem; } g_ring[3];
static int vkp_completion_unknown(void) { return quarantine; }
static int vkp_framegen_wait_idle(void) { waits++; if (failed_wait) return 0; idle++; return 1; }
static void vkp_effects_forget_image(int image) { assert(idle == 1); forgotten[image]++; }
static void destroy_image(int d, int image, const void *a) {
    assert(forgotten[image] == 1); images++;
}
static void destroy_view(int d, int view, const void *a) { assert(idle == 1); views++; }
static void free_memory(int d, int mem, const void *a) { assert(images > memory); memory++; }
static void fge_forget_targets(void) { assert(images == 3); engine++; }
static void vkp_framegen_set_layer_timing(int layer) { (void)layer; }
static void vkp_framegen_completed(void) {}
static struct {
    void (*DestroyImage)(int, int, const void *);
    void (*DestroyImageView)(int, int, const void *);
    void (*FreeMemory)(int, int, const void *);
} vk = {destroy_image, destroy_view, free_memory};
'''
        code += function(source, 'destroy_ring')
        code += function(source, 'vkp_framegen_idle')
        code += r'''
int main(void) {
    for (int i = 0; i < 3; i++) g_ring[i].img = g_ring[i].view = g_ring[i].mem = i + 1;
    quarantine = 1;
    assert(!destroy_ring() && g_ring_n == 3 && !waits && !images && !views && !memory && !engine);
    quarantine = 0;
    failed_wait = 1;
    assert(!destroy_ring() && g_ring_n == 3 && waits == 1 && !images && !views && !memory && !engine);
    failed_wait = 0;
    g_engine_kind = 0;
    vkp_framegen_idle();
    assert(idles == 1 && !stops);
    g_engine_kind = 2;
    g_armed = 0;
    clock_ns = 1;
    vkp_framegen_idle();
    clock_ns += 249999999;
    vkp_framegen_idle();
    assert(!stops && g_ring_n == 3);
    g_armed = 1;
    vkp_framegen_idle();
    g_kind = 3;
    vkp_framegen_idle();
    assert(!stops);
    clock_ns += 250000000;
    quarantine = 1;
    vkp_framegen_idle();
    assert(!stops && g_engine_ok);
    quarantine = 0;
    vkp_framegen_idle();
    vkp_framegen_idle();
    assert(stops == 1 && !g_engine_ok && g_engine_kind == -1);
    assert(g_ring_n == 0 && images == 3 && views == 3 && memory == 3 && engine == 1);
    for (int i = 0; i < 3; i++) assert(!g_ring[i].img && !g_ring[i].view && !g_ring[i].mem);
    assert(destroy_ring());
    assert(waits == 2 && idle == 1 && engine == 1);
}
'''
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            probe = folder / 'ring.c'
            binary = folder / 'ring'
            probe.write_text(code)
            subprocess.run([compiler, '-std=c11', str(probe), '-o', str(binary)], check=True,
                           capture_output=True, text=True)
            subprocess.run([str(binary)], check=True, capture_output=True, timeout=10)

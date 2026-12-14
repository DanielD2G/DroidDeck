from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

PATCH = Path(__file__).resolve().parents[1] / "experiments/vkd3d-turnip/turnip-private-images.patch"


class PrivateImageTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "requires a C compiler")
    def test_compiled_vkd3d_policy(self):
        patch = PATCH.read_text()
        body = "\n".join(line[1:] for line in patch.splitlines()
                         if line.startswith("+") and not line.startswith("+++"))
        source = body[:body.index("\n}") + 2]
        driver = """
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
typedef unsigned UINT;
enum {
    VKD3D_RESOURCE_COMMITTED=1, VKD3D_RESOURCE_PLACED=2, VKD3D_RESOURCE_RESERVED=4, VKD3D_RESOURCE_EXTERNAL=32,
    D3D12_HEAP_TYPE_DEFAULT=1, D3D12_HEAP_FLAG_SHARED=1, D3D12_HEAP_FLAG_SHARED_CROSS_ADAPTER=32,
    D3D12_HEAP_FLAG_CREATE_NOT_ZEROED=4096, VK_DRIVER_ID_MESA_TURNIP=18, VK_IMAGE_ASPECT_COLOR_BIT=1,
    D3D12_RESOURCE_DIMENSION_TEXTURE2D=3, D3D12_TEXTURE_LAYOUT_UNKNOWN=0,
    D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS=4, VK_IMAGE_TILING_OPTIMAL=0
};
typedef struct { UINT Type; } D3D12_HEAP_PROPERTIES;
typedef struct { UINT Dimension, Layout, Flags; } D3D12_RESOURCE_DESC1;
struct format { UINT vk_aspect_mask, vk_image_tiling; bool blocks; };
struct d3d12_resource { UINT flags, heap_flags; struct format *format; };
struct d3d12_device {
    struct {
        struct { UINT driverID; } vulkan_1_2_properties;
        struct { bool imageCompressionControl; } image_compression_control_features;
        struct { bool zeroInitializeDeviceMemory; } zero_initialize_device_memory_features;
    } device_info;
};
static bool vkd3d_format_is_compressed(const struct format *f) { return f->blocks; }
""" + source + """
int main(void) {
    struct d3d12_device dev = {{{18}, {true}, {true}}};
    D3D12_HEAP_PROPERTIES heap = {1};
    D3D12_RESOURCE_DESC1 desc = {3,0,0};
    struct format fmt = {1,0,false};
    struct d3d12_resource res = {1,0,&fmt};
    #define eligible(h, r, n) vkd3d_allow_private_image_compression(&dev, h, &desc, r, n)
    assert(!eligible(NULL, &res, 0));
    assert(!eligible(&heap, NULL, 0));
    assert(!eligible(&heap, &res, 1));
    #define check() eligible(&heap, &res, 0)
    #define reject(field, val) do { unsigned old = field; field = val; assert(!check()); field = old; } while(0)
    reject(heap.Type, 2);
    reject(desc.Dimension, 4);
    reject(desc.Layout, 1);
    reject(fmt.vk_aspect_mask, 2);
    reject(fmt.vk_image_tiling, 1);
    reject(fmt.blocks, true);
    reject(dev.device_info.vulkan_1_2_properties.driverID, 3);
    reject(dev.device_info.image_compression_control_features.imageCompressionControl, false);
    reject(dev.device_info.zero_initialize_device_memory_features.zeroInitializeDeviceMemory, false);
    for (unsigned r = 0; r < 64; ++r)
    for (unsigned h = 0; h < 8; ++h)
    for (unsigned f = 0; f < 256; ++f) {
        res.flags = r;
        res.heap_flags = (h & 1) | ((h & 2) << 4) | ((h & 4) << 10);
        desc.Flags = f;
        assert(check() == ((r & 39) == 1 && !h && (!f || f == 4)));
    }
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "private"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", "-x", "c", "-o", str(exe), "-"],
                           input=driver, text=True, check=True)
            subprocess.run([str(exe)], check=True)

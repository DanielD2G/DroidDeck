from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

PATCH = (
    Path(__file__).resolve().parents[1]
    / "experiments/vkd3d-turnip/turnip-resource-barrier.patch"
)

STUBS = r"""
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <string.h>
typedef uint64_t VkAccessFlags2;
enum {
    VK_ACCESS_2_SHADER_READ_BIT=1, VK_ACCESS_2_SHADER_WRITE_BIT=2, VK_ACCESS_2_UNIFORM_READ_BIT=4,
    VK_ACCESS_2_VERTEX_ATTRIBUTE_READ_BIT=8, VK_ACCESS_2_INDEX_READ_BIT=16,
    VK_ACCESS_2_INDIRECT_COMMAND_READ_BIT=32, VK_ACCESS_2_ACCELERATION_STRUCTURE_READ_BIT_KHR=64,
    VK_ACCESS_2_ACCELERATION_STRUCTURE_WRITE_BIT_KHR=128, VKD3D_RESOURCE_RESERVED=1,
    VKD3D_RESOURCE_EXTERNAL=2, VKD3D_RESOURCE_LINEAR_STAGING_COPY=4, VKD3D_RESOURCE_ACCELERATION_STRUCTURE=8,
    VK_DRIVER_ID_MESA_TURNIP=18, VK_STRUCTURE_TYPE_DEPENDENCY_INFO=3,
    VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2=5, VK_QUEUE_FAMILY_IGNORED=99, VK_IMAGE_ASPECT_COLOR_BIT=1,
    D3D12_RESOURCE_FLAG_ALLOW_UNORDERED_ACCESS=4, D3D12_RESOURCE_BARRIER_ALL_SUBRESOURCES=42,
    VK_IMAGE_LAYOUT_GENERAL=7
};
typedef struct {
    uint64_t srcStageMask, srcAccessMask, dstStageMask, dstAccessMask;
    int sType, buffer, srcQueueFamilyIndex, dstQueueFamilyIndex;
    uint64_t offset, size;
} VkMemoryBarrier2, VkBufferMemoryBarrier2, VkImageMemoryBarrier2;
typedef struct {
    int sType, bufferMemoryBarrierCount, imageMemoryBarrierCount;
    VkBufferMemoryBarrier2 *pBufferMemoryBarriers;
    VkImageMemoryBarrier2 *pImageMemoryBarriers;
} VkDependencyInfo;
struct d3d12_command_list_barrier_batch {
    VkMemoryBarrier2 vk_memory_barrier;
    int image_barrier_count;
};
struct vkd3d_vk_device_procs { int id; };
struct device {
    struct vkd3d_vk_device_procs vk_procs;
    struct {
        struct { int driverID; } vulkan_1_2_properties;
        struct { struct { bool sparseResidencyAliased; } features; } features2;
    } device_info;
};
struct d3d12_command_list {
    struct device *device;
    struct { int vk_command_buffer; } cmd;
};
struct format { unsigned vk_aspect_mask; };
struct d3d12_resource {
    int flags, buffer;
    struct { struct { int vk_buffer; } resource; uint64_t offset; } mem;
    struct { uint64_t Width; int Flags; } desc;
    struct { int vk_image; } res;
    struct format *format;
};
static bool skip;
static int cleanup, emitted;
#define VKD3D_CONFIG_FLAG_IS_SET(x) skip
#define d3d12_resource_is_buffer(r) ((r)->buffer)
#define d3d12_command_list_check_end_of_command_list_cleanup(l) (++cleanup)
#define VK_CALL(x) do {assert(vk_procs->id == 9); x;} while (0)
static void vk_image_memory_barrier_for_transition(VkImageMemoryBarrier2 *m,
        const struct d3d12_resource *r, int sub, int old, int layout, uint64_t a, uint64_t b,
        uint64_t c, uint64_t d, int decay) {
    assert(r->res.vk_image == 101 && sub == 42 && old == 7 && layout == 7 && !decay);
    *m = (VkMemoryBarrier2){.srcStageMask=a, .srcAccessMask=b, .dstStageMask=c, .dstAccessMask=d};
}
static void vkCmdPipelineBarrier2(int cmd, VkDependencyInfo *dep) {
    assert(cmd==19 && dep->sType==3 && cleanup==emitted+1);
    assert(dep->bufferMemoryBarrierCount+dep->imageMemoryBarrierCount==1);
    VkMemoryBarrier2 *m;
    if (dep->bufferMemoryBarrierCount) {
        m=dep->pBufferMemoryBarriers;
        assert(!dep->pImageMemoryBarriers && m->buffer==50 && m->sType==5);
        assert(m->size==512 && m->offset==(1ull<<33));
        assert(m->srcQueueFamilyIndex==99 && m->dstQueueFamilyIndex==99);
    } else {
        m=dep->pImageMemoryBarriers;
        assert(!dep->pBufferMemoryBarriers);
    }
    assert(m->srcStageMask==(1ull<<38) && m->dstStageMask==13);
    assert(m->srcAccessMask==3 && m->dstAccessMask==1);
    emitted++;
}
"""

MAIN = r"""
int main(void) {
    struct device d={.vk_procs.id=9, .device_info.vulkan_1_2_properties.driverID=18,
                     .device_info.features2.features.sparseResidencyAliased=true};
    struct d3d12_command_list l={.device=&d, .cmd.vk_command_buffer=19};
    struct d3d12_command_list_barrier_batch batch={.vk_memory_barrier={
        .srcStageMask=1ull<<38, .dstStageMask=13, .srcAccessMask=3, .dstAccessMask=1}};
    struct format fmt={1};
    struct d3d12_resource r={.buffer=1, .mem.resource.vk_buffer=50, .mem.offset=1ull<<33,
        .desc.Width=512, .res.vk_image=101, .format=&fmt, .desc.Flags=4};
#define TRY(ptr) d3d12_command_list_try_resource_barrier(&l,&batch,ptr)
#define REJECT(key,bad,good) do {key=bad; assert(!TRY(&r)); key=good;}while(0)
    assert(!TRY(NULL));
    assert(TRY(&r) && emitted==1);
    for(int f=1;f<=8;f*=2) REJECT(r.flags,f,0);
    REJECT(batch.image_barrier_count,1,0);
    REJECT(skip,true,false);
    REJECT(d.device_info.vulkan_1_2_properties.driverID,3,18);
    REJECT(d.device_info.features2.features.sparseResidencyAliased,false,true);
    REJECT(batch.vk_memory_barrier.srcStageMask,0,1ull<<38);
    REJECT(batch.vk_memory_barrier.dstStageMask,0,13);
    REJECT(batch.vk_memory_barrier.srcAccessMask,1,3);
    REJECT(batch.vk_memory_barrier.dstAccessMask,1ull<<39,1);
    REJECT(r.mem.resource.vk_buffer,0,50);
    REJECT(r.desc.Width,0,512);
    r.buffer=0;
    REJECT(r.desc.Flags,0,4);
    REJECT(r.res.vk_image,0,101);
    REJECT(fmt.vk_aspect_mask,2,1);
    assert(TRY(&r) && emitted==2 && cleanup==2);
    return 0;
}
"""


class ScopedBarrierTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "requires C compiler")
    def test_compiled_dispatch(self):
        additions = "\n".join(
            line[1:]
            for line in PATCH.read_text().splitlines()
            if line.startswith("+") and not line.startswith("+++")
        )
        helper = additions[: additions.index("\n}") + 2]
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp, "test")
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
                input=STUBS + helper + MAIN,
                text=True,
                check=True,
            )
            subprocess.run([exe], check=True)

"""Compare the actual root-push functions against stock vkd3d with byte-exact mock Vulkan writes."""

from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def extract(src, label):
    start = src.index("static void d3d12_command_list_update_root_constants(")
    end = src.index(
        "static unsigned int d3d12_command_list_fetch_root_descriptor_vas", start
    )
    func = src[start:end].replace(
        "d3d12_command_list_update_root_constants", label + "_constants"
    )
    va = src.index(
        "    else if (va_count)\n",
        src.index("static void d3d12_command_list_update_root_descriptors("),
    )
    stop = src.index("#ifdef VKD3D_ENABLE_DESCRIPTOR_QA", va)
    return (
        func
        + r"""
static unsigned LABEL(struct d3d12_command_list *list, struct vkd3d_pipeline_bindings b,
        unsigned va_count, VkShaderStageFlags push_stages) {
    const struct vkd3d_vk_device_procs *vk_procs = &list->device->vk_procs;
    struct vkd3d_pipeline_bindings *bindings = &b;
    const struct d3d12_root_signature *root_signature = b.root_signature;
    (void)root_signature;
    VkPipelineLayout layout = 7;
    union {uint64_t root_descriptor_vas[32]; uint32_t root_constants[64];} root_parameter_data;
    memset(&root_parameter_data, 0xa5, sizeof(root_parameter_data));
    for (unsigned i = 0; i < va_count; ++i)
        root_parameter_data.root_descriptor_vas[i] = 0x1234567800000000ull + i;
    calls = 0;
    if (0) {}
    VA_BRANCH
    if (bindings->root_constant_dirty_mask)
        LABEL_constants(list, bindings, layout, push_stages);
    assert(!bindings->root_constant_dirty_mask);
    return calls;
}
""".replace("VA_BRANCH", src[va:stop]).replace("LABEL", label)
    )


HEADER = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <assert.h>
typedef unsigned VkPipelineLayout, VkShaderStageFlags;
struct vkd3d_shader_root_constant {unsigned constant_index, constant_count;};
struct d3d12_root_signature {
    struct vkd3d_shader_root_constant c[64];
    uint64_t root_constant_mask;
    unsigned descriptor_table_offset;
};
struct vkd3d_pipeline_bindings {
    struct d3d12_root_signature *root_signature;
    uint64_t root_constant_dirty_mask;
    uint32_t root_constants[64];
};
struct vkd3d_vk_device_procs {int unused;};
struct device {struct vkd3d_vk_device_procs vk_procs; unsigned heap;};
struct d3d12_command_list {struct device *device; struct {unsigned vk_command_buffer;} cmd;};
typedef struct {unsigned sType, offset; struct {const void *address; size_t size;} data;} VkPushDataInfoEXT;
#define VK_STRUCTURE_TYPE_PUSH_DATA_INFO_EXT 8
#define VK_CALL(x) ((void)vk_procs, x)
static unsigned calls, stages, heap;
static uint8_t state[256];
static void record(unsigned cmd, unsigned offset, unsigned size, const void *src) {
    assert(cmd == 23 && offset % 4 == 0 && size && size % 4 == 0 && offset + size <= 256);
    ++calls;
    memcpy(state + offset, src, size);
}
static void vkCmdPushDataEXT(unsigned cmd, const VkPushDataInfoEXT *i) {
    assert(heap && i->sType == VK_STRUCTURE_TYPE_PUSH_DATA_INFO_EXT);
    record(cmd, i->offset, i->data.size, i->data.address);
}
static void vkCmdPushConstants(unsigned cmd, unsigned layout, unsigned flags,
        unsigned offset, unsigned size, const void *data) {
    assert(!heap && layout == 7 && flags == stages && flags);
    record(cmd, offset, size, data);
}
static unsigned d3d12_device_use_descriptor_heap(const struct device *d) {return d->heap;}
static unsigned vkd3d_bitmask_iter64(uint64_t *mask) {
    assert(*mask);
    unsigned i = __builtin_ctzll(*mask);
    *mask &= *mask - 1;
    return i;
}
static const struct vkd3d_shader_root_constant *root_signature_get_32bit_constants(
        const struct d3d12_root_signature *r, unsigned i) {
    assert(r->root_constant_mask & (1ull << i));
    return &r->c[i];
}
"""


MAIN = r"""
static uint32_t rng = 41;
static uint32_t next(void) {
    rng ^= rng << 13;
    rng ^= rng >> 17;
    rng ^= rng << 5;
    return rng;
}
int main(void) {
    unsigned old_total = 0, new_total = 0;
    for (unsigned trial = 0; trial < 50000; trial++) {
        heap = trial & 1;
        stages = trial & 2 ? 0x20 : (trial & 4 ? 0x1f : 0);
        struct device d = {{0}, heap};
        struct d3d12_command_list list = {&d, {23}};
        struct d3d12_root_signature r = {0};
        struct vkd3d_pipeline_bindings b = {.root_signature = &r};
        unsigned vas = trial < 16 ? 0 : next() % 33, pos = vas * 2;
        for (unsigned i = 0; i < 64; i++) {
            b.root_constants[i] = next();
            if (pos == 64 || (trial >= 16 && !(next() % 3))) continue;
            unsigned count = trial < 16 ? 1 : 1 + next() % 4;
            if (pos + count > 64) count = 64 - pos;
            r.c[i] = (struct vkd3d_shader_root_constant){pos, count};
            r.root_constant_mask |= 1ull << i;
            if (trial % 5 == 0 || (next() & 1)) b.root_constant_dirty_mask |= 1ull << i;
            pos += count;
        }
        r.descriptor_table_offset = pos * 4;
        uint8_t expected[256];
        memset(state, 0x3a, sizeof(state));
        unsigned old = original(&list, b, vas, stages);
        memcpy(expected, state, sizeof(state));
        memset(state, 0x3a, sizeof(state));
        unsigned new_count = candidate(&list, b, vas, stages);
        assert(!memcmp(expected, state, sizeof(state)));
        assert(new_count <= old);
        old_total += old;
        new_total += new_count;
    }
    assert(new_total < old_total);
    printf("50000 cases, control %u calls, candidate %u calls\n", old_total, new_total);
}
"""


if __name__ == "__main__":
    patch = Path(__file__).resolve().with_name("roots.patch")
    source = (Path(sys.argv[1]) / "libs/vkd3d/command.c").read_text()
    with TemporaryDirectory() as folder:
        path = Path(folder) / "command.c"
        path.write_text(source)
        subprocess.run(
            ["patch", "-s", "-f", str(path), "-i", str(patch)], check=True, cwd=folder
        )
        code = (
            HEADER
            + extract(source, "original")
            + extract(path.read_text(), "candidate")
            + MAIN
        )
        binary = Path(folder) / "check"
        subprocess.run(
            [
                "clang",
                "-std=c11",
                "-Wall",
                "-Werror",
                "-O2",
                "-fsanitize=undefined,address",
                "-x",
                "c",
                "-",
                "-o",
                binary,
            ],
            input=code,
            text=True,
            check=True,
        )
        subprocess.run([binary], check=True)

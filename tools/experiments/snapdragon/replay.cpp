#define VK_NO_PROTOTYPES
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <initializer_list>
#include <vulkan/vulkan.h>

#define ENTRY_POINTS(X) \
    X(vkAllocateCommandBuffers) \
    X(vkAllocateDescriptorSets) \
    X(vkAllocateMemory) \
    X(vkBeginCommandBuffer) \
    X(vkBindBufferMemory) \
    X(vkBindImageMemory) \
    X(vkCmdBindDescriptorSets) \
    X(vkCmdBindPipeline) \
    X(vkCmdCopyBufferToImage) \
    X(vkCmdCopyImageToBuffer) \
    X(vkCmdDispatch) \
    X(vkCmdPipelineBarrier) \
    X(vkCreateBuffer) \
    X(vkCreateCommandPool) \
    X(vkCreateComputePipelines) \
    X(vkCreateDescriptorPool) \
    X(vkCreateDescriptorSetLayout) \
    X(vkCreateDevice) \
    X(vkCreateImage) \
    X(vkCreateImageView) \
    X(vkCreatePipelineLayout) \
    X(vkCreateSampler) \
    X(vkCreateShaderModule) \
    X(vkEndCommandBuffer) \
    X(vkEnumeratePhysicalDevices) \
    X(vkGetBufferMemoryRequirements) \
    X(vkGetDeviceQueue) \
    X(vkGetImageMemoryRequirements) \
    X(vkGetPhysicalDeviceMemoryProperties) \
    X(vkGetPhysicalDeviceProperties) \
    X(vkMapMemory) \
    X(vkQueueSubmit) \
    X(vkQueueWaitIdle) \
    X(vkUpdateDescriptorSets) \
    X(vkGetPhysicalDeviceQueueFamilyProperties)
#define FUNCTION(n) static PFN_##n n;
ENTRY_POINTS(FUNCTION)
#undef FUNCTION
#define CK(x)                                                                                                          \
    do {                                                                                                               \
        VkResult res = (x);                                                                                            \
        if (res) {                                                                                                     \
            printf("failed %s: %d\n", #x, res);                                                                        \
            exit(1);                                                                                                   \
        }                                                                                                              \
    } while (0)
const int w = 960, h = 544;
VkInstance instance;
VkPhysicalDevice phy;
VkDevice d;
VkQueue q;
VkPhysicalDeviceMemoryProperties mem;
uint32_t memory(uint32_t mask, VkMemoryPropertyFlags flags) {
    for (unsigned j = 0; j < mem.memoryTypeCount; j++)
        if ((mask & (1u << j)) && (mem.memoryTypes[j].propertyFlags & flags) == flags)
            return j;
    abort();
}
struct Img {
    VkImage i;
    VkDeviceMemory m;
    VkImageView v;
    void init(int width, int height, VkFormat fmt) {
        VkImageCreateInfo ci{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
        ci.imageType = VK_IMAGE_TYPE_2D;
        ci.extent = {(unsigned)width, (unsigned)height, 1};
        ci.mipLevels = 1;
        ci.arrayLayers = 1;
        ci.samples = VK_SAMPLE_COUNT_1_BIT;
        ci.format = fmt;
        ci.usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_SAMPLED_BIT |
                   VK_IMAGE_USAGE_STORAGE_BIT;
        CK(vkCreateImage(d, &ci, 0, &i));
        VkMemoryRequirements req;
        vkGetImageMemoryRequirements(d, i, &req);
        VkMemoryAllocateInfo ma{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, nullptr, req.size,
                                memory(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)};
        CK(vkAllocateMemory(d, &ma, nullptr, &m));
        CK(vkBindImageMemory(d, i, m, 0));
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = i;
        vi.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vi.format = fmt;
        vi.subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
        CK(vkCreateImageView(d, &vi, nullptr, &v));
    }
};
struct Buf {
    VkBuffer b;
    VkDeviceMemory m;
    void *data;
    void init(int bytes) {
        VkBufferCreateInfo ci{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        ci.size = bytes;
        ci.usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT;
        CK(vkCreateBuffer(d, &ci, 0, &b));
        VkMemoryRequirements req;
        vkGetBufferMemoryRequirements(d, b, &req);
        VkMemoryAllocateInfo ma{
            VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, nullptr, req.size,
            memory(req.memoryTypeBits, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)};
        CK(vkAllocateMemory(d, &ma, nullptr, &m));
        CK(vkBindBufferMemory(d, b, m, 0));
        CK(vkMapMemory(d, m, 0, bytes, 0, &data));
    }
};
const uint32_t cut[] =
#include "snapdragon_cut.inc"
;
const uint32_t resolve[] =
#include "snapdragon_resolve.inc"
;
const uint32_t interpolate[] =
#include "snapdragon_interpolate.inc"
;

int main(int argc, char **argv) {
    if (argc != 2) {
        fprintf(stderr, "Pass a Vulkan library with vkGetInstanceProcAddr\n");
        return 2;
    }
    auto lib = dlopen(argv[1], RTLD_NOW | RTLD_LOCAL);
    if (!lib) {
        puts(dlerror());
        return 1;
    }
    auto get = (PFN_vkGetInstanceProcAddr)dlsym(lib, "vkGetInstanceProcAddr");
    if (!get) return 2;
    auto vkCreateInstance = (PFN_vkCreateInstance)get(nullptr, "vkCreateInstance");
    if (!vkCreateInstance) return 2;
    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.apiVersion = VK_API_VERSION_1_1;
    VkInstanceCreateInfo ci{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ci.pApplicationInfo = &app;
    CK(vkCreateInstance(&ci, 0, &instance));
#define LOAD(n)                                                                                                        \
    n = (PFN_##n)get(instance, #n);                                                                                    \
    assert(n);
    ENTRY_POINTS(LOAD)
#undef LOAD
#undef ENTRY_POINTS
    uint32_t count = 8;
    VkPhysicalDevice devices[8];
    CK(vkEnumeratePhysicalDevices(instance, &count, devices));
    assert(count);
    phy = devices[0];
    vkGetPhysicalDeviceMemoryProperties(phy, &mem);
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(phy, &properties);
    puts(properties.deviceName);
    VkQueueFamilyProperties families[32];
    count = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(phy, &count, families);
    uint32_t family = 0;
    while (family < count && !(families[family].queueFlags & VK_QUEUE_COMPUTE_BIT))
        ++family;
    assert(family < count);
    float priority = 1;
    VkDeviceQueueCreateInfo qi{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, 0, 0, family, 1, &priority};
    VkPhysicalDeviceFeatures features{};
    features.shaderStorageImageExtendedFormats = VK_TRUE;
    VkDeviceCreateInfo dc{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, 0, 0, 1, &qi};
    dc.pEnabledFeatures = &features;
    CK(vkCreateDevice(phy, &dc, NULL, &d));
    vkGetDeviceQueue(d, family, 0, &q);
    VkCommandPoolCreateInfo cp{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    cp.queueFamilyIndex = family;
    VkCommandPool pool;
    CK(vkCreateCommandPool(d, &cp, 0, &pool));
    VkCommandBuffer cmd;
    VkCommandBufferAllocateInfo ca{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, 0, pool,
                                   VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1};
    CK(vkAllocateCommandBuffers(d, &ca, &cmd));
    VkSamplerCreateInfo sc{VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO};
    sc.magFilter = sc.minFilter = VK_FILTER_LINEAR;
    sc.addressModeU = sc.addressModeV = sc.addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE;
    VkSampler sampler;
    CK(vkCreateSampler(d, &sc, nullptr, &sampler));
    constexpr int W = 1920, H = 1080;
    constexpr auto rgba = VK_FORMAT_R8G8B8A8_UNORM, gray = VK_FORMAT_R8_UNORM, vec = VK_FORMAT_R16G16B16A16_SFLOAT;
    struct Spec {
        unsigned x, y;
        VkFormat format;
        int bytes;
    };
    Spec specs[] = {{W, H, rgba, 4},        {w, h, gray, 1}, {w / 8, h / 8, vec, 8},
                    {W, H, rgba, 4},        {w, h, gray, 1}, {W, H, rgba, 4},
                    {w / 8, h / 8, vec, 8}, {1, 1, gray, 1}, {w / 2, h / 2, vec, 8}};
    enum { Current, PrevY, Fwd, Result, CurrY, Previous, Back, Mask, Motion, N };
    Img img[N];
    Buf buf[N]{};
    VkBufferImageCopy rect[N]{};
    for (int i = 0; i < N; i++) {
        auto [x, y, fmt, bytes] = specs[i];
        img[i].init(x, y, fmt);
        if (i <= Mask)
            buf[i].init(x * y * bytes);
        rect[i].imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        rect[i].imageExtent = {x, y, 1};
    }
    const int imageAt[] = {Current, CurrY, PrevY, Fwd, Result, CurrY, Previous, Back, Mask, Mask, Motion, Motion};
    VkDescriptorSetLayoutBinding slots[12]{};
    for (unsigned i = 0; i < 12; i++)
        slots[i] = {i,
                    i == 1 || i == 4 || i == 8 || i == 10 ? VK_DESCRIPTOR_TYPE_STORAGE_IMAGE
                                                          : VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
                    1, VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayout layout;
    VkDescriptorSetLayoutCreateInfo sl{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, 0, 0, 12, slots};
    CK(vkCreateDescriptorSetLayout(d, &sl, 0, &layout));
    VkDescriptorPool dp;
    VkDescriptorPoolSize sizes[] = {{VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 8},
                                    {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 4}};
    VkDescriptorPoolCreateInfo dpci{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, 0, 0, 1, 2, sizes};
    CK(vkCreateDescriptorPool(d, &dpci, 0, &dp));
    VkDescriptorSet set;
    VkDescriptorSetAllocateInfo sa{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, 0, dp, 1, &layout};
    CK(vkAllocateDescriptorSets(d, &sa, &set));
    VkDescriptorImageInfo info[12]{};
    VkWriteDescriptorSet writes[12]{};
    for (unsigned i = 0; i < 12; ++i) {
        info[i] = {sampler, img[imageAt[i]].v, VK_IMAGE_LAYOUT_GENERAL};
        writes[i] = {VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, 0, set, i, 0, 1, slots[i].descriptorType, &info[i]};
    }
    vkUpdateDescriptorSets(d, 12, writes, 0, 0);
    VkPipelineLayout pl;
    VkPipelineLayoutCreateInfo pli{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, 0, 0, 1, &layout};
    CK(vkCreatePipelineLayout(d, &pli, 0, &pl));
    VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CK(vkBeginCommandBuffer(cmd, &begin));
    auto barrier = [&](int i, VkImageLayout old, VkAccessFlags a, VkAccessFlags b) {
        VkImageMemoryBarrier mb{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
                                0,
                                a,
                                b,
                                old,
                                VK_IMAGE_LAYOUT_GENERAL,
                                VK_QUEUE_FAMILY_IGNORED,
                                VK_QUEUE_FAMILY_IGNORED,
                                img[i].i,
                                {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, 0, 0, 0,
                             1, &mb);
    };
    for (int i = 0; i < N; i++) {
        bool dest = i == Result || i >= Mask;
        barrier(i, VK_IMAGE_LAYOUT_UNDEFINED, 0, dest ? VK_ACCESS_SHADER_WRITE_BIT : VK_ACCESS_TRANSFER_WRITE_BIT);
        if (dest)
            continue;
        vkCmdCopyBufferToImage(cmd, buf[i].b, img[i].i, VK_IMAGE_LAYOUT_GENERAL, 1, &rect[i]);
        barrier(i, VK_IMAGE_LAYOUT_GENERAL, VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
    }
    auto dispatch = [&](const auto &code, int target) {
        VkShaderModuleCreateInfo mi{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, 0, 0, sizeof(code), code};
        VkShaderModule mod;
        CK(vkCreateShaderModule(d, &mi, 0, &mod));
        VkComputePipelineCreateInfo pi{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
        pi.layout = pl;
        pi.stage = {
            VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, 0, 0, VK_SHADER_STAGE_COMPUTE_BIT, mod, "main"};
        VkPipeline pipe;
        CK(vkCreateComputePipelines(d, 0, 1, &pi, 0, &pipe));
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipe);
        vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pl, 0, 1, &set, 0, 0);
        vkCmdDispatch(cmd, (specs[target].x + 15) / 16, (specs[target].y + 7) / 8, 1);
        barrier(target, VK_IMAGE_LAYOUT_GENERAL, VK_ACCESS_SHADER_WRITE_BIT,
                target == Result ? VK_ACCESS_TRANSFER_READ_BIT : VK_ACCESS_SHADER_READ_BIT);
    };
    dispatch(cut, Mask);
    dispatch(resolve, Motion);
    dispatch(interpolate, Result);
    vkCmdCopyImageToBuffer(cmd, img[Result].i, VK_IMAGE_LAYOUT_GENERAL, buf[Result].b, 1, &rect[Result]);
    barrier(Mask, VK_IMAGE_LAYOUT_GENERAL, VK_ACCESS_SHADER_WRITE_BIT | VK_ACCESS_SHADER_READ_BIT,
            VK_ACCESS_TRANSFER_READ_BIT);
    vkCmdCopyImageToBuffer(cmd, img[Mask].i, VK_IMAGE_LAYOUT_GENERAL, buf[Mask].b, 1, &rect[Mask]);
    CK(vkEndCommandBuffer(cmd));
    VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &cmd;

    int failures = 0;
    enum Scene { Pan, Foreground, Overlay, Dark, Vertical, Cut, Invalid };
    for (auto mode : {Pan, Foreground, Overlay, Dark, Vertical, Cut, Invalid})
        for (int dx : {0, 12, 16, 24, 32, 48, 64, -32}) {
            if (mode >= Cut && dx != 32)
                continue;
            bool fixed = mode == Overlay || mode == Dark;
            int left = mode == Vertical ? 497 : 832, width = fixed ? 4 : 96;
            auto bar = [&](int x) { return x >= left && x < left + width; };
            auto sample = [&](int x, int offset) -> unsigned {
                if (mode == Cut)
                    return offset ? 12 : 228;
                if (bar(x - (fixed ? 0 : offset)))
                    return mode == Dark ? 0 : 255;
                if (mode == Dark)
                    return 160 + (((x - offset + W) / 4 * 11 + 32) % 80);
                if (mode == Foreground)
                    return 0;
                return 16 + (((x - offset + W) / 4 * 11 + 32) % 80);
            };
            for (int end = 0; end < 2; ++end) {
                int shift = end ? 0 : -dx;
                for (int y = 0; y < H; ++y)
                    for (int x = 0; x < W; ++x)
                        ((unsigned *)buf[end ? Current : Previous].data)[y * W + x] =
                            0xff000000 | sample(mode == Vertical ? y : x, shift) * 0x010101;
                for (int y = 0; y < h; ++y)
                    for (int x = 0; x < w; ++x)
                        ((uint8_t *)buf[end ? CurrY : PrevY].data)[y * w + x] =
                            sample(mode == Vertical ? y * H / h : 2 * x, shift);
                auto *flow = (_Float16 *)buf[end ? Back : Fwd].data;
                memset(flow, 0, w / 8 * h / 8 * 8);
                for (int y = 0; y < h / 8; ++y)
                    for (int x = 0; x < w / 8; ++x) {
                        float move = mode == Foreground && !bar(16 * x + 8 - shift) ? 0 : dx / 2.0f;
                        if (mode == Vertical) move = dx * float(h) / H;
                        flow[4 * (y * w / 8 + x) + (mode == Vertical)] = mode == Invalid ? NAN : (end ? -move : move);
                    }
            }
            CK(vkQueueSubmit(q, 1, &submit, 0));
            CK(vkQueueWaitIdle(q));
            int wrong = (*(uint8_t *)buf[Mask].data > 127) != (mode == Cut);
            for (int y = 0; y < H; y++)
                for (int x = 0; x < W; x++) {
                    unsigned actual = ((unsigned *)buf[Result].data)[y * W + x];
                    unsigned expected = sample(mode == Vertical ? y : x, mode >= Cut ? -dx : -dx / 2);
                    if (mode >= Cut)
                        wrong += actual != (0xff000000 | expected * 0x010101);
                    else
                        wrong += ((actual & 255) > 127) != (expected > 127);
                }
            const char *labels[] = {"pan", "foreground", "overlay", "dark UI", "vertical", "cut", "invalid"};
            printf("%-12s dx=%3d wrong=%d\n", labels[mode], dx, wrong);
            failures += wrong > 0;
        }
    return failures ? 1 : 0;
}

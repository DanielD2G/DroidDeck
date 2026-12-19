#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define CHECK(cmd)                                                                                           \
    do {                                                                                                     \
        VkResult r = (cmd);                                                                                  \
        if (r != VK_SUCCESS) {                                                                               \
            fprintf(stderr, "line %d: %s = %d\n", __LINE__, #cmd, r);                                        \
            return 2;                                                                                        \
        }                                                                                                    \
    } while (0)

static unsigned long long now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_BOOTTIME, &t);
    return (unsigned long long)t.tv_sec * 1000000000 + t.tv_nsec;
}


static uint32_t make_value(uint32_t n)
{
    return ((n + 283u) * 0x91e10da5u) ^ ((n + 17u) * 0x673fa52fu >> 15);
}

static uint32_t answer(uint32_t i, uint32_t row_mask, uint32_t offset, unsigned width)
{
    uint32_t sums[4] = {1, 2, 3, 4};
    for (unsigned row = 0; row < 4; row++) {
        uint32_t base = (((i / 64u) * (row * 16u + 19u) + offset * (row * 9u + 3u)) & row_mask) * width;
        for (unsigned col = 0; col < width; col++)
            for (unsigned j = 0; j < 4; j++)
                sums[j] += make_value(4 * (base + col) + j) * ((i ^ (row * 8 + col + 1)) | 1u);
    }
    return sums[0] ^ sums[1] ^ sums[2] ^ sums[3];
}
int main(int argc, char **argv)
{
    if (argc != 4)
        return 2;
    unsigned width = (unsigned)atoi(argv[3]);
    if (width < 4 || width > 8)
        return 2;
    int software = !strcmp(argv[2], "software");
    if (!software && strcmp(argv[2], "device"))
        return 2;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName = "DD buffer rows",
                             .apiVersion = VK_API_VERSION_1_3};
    VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&ic, NULL, &instance));
    uint32_t n = 1;
    VkPhysicalDevice gpu;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    if (n != 1)
        return 3;
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    printf("device=%s vendor=%x id=%x\n", props.deviceName, props.vendorID, props.deviceID);
    if (software ? props.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU
                 : (props.deviceID != 0x44050a31 || props.vendorID != 0x5143))
        return 4;
    VkQueueFamilyProperties q[16];
    n = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &n, q);
    uint32_t family = 0;
    while (family < n && !(q[family].queueFlags & VK_QUEUE_COMPUTE_BIT))
        ++family;
    if (family == n)
        return 5;
    float priority = 0.5f;
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                  .queueFamilyIndex = family,
                                  .queueCount = 1,
                                  .pQueuePriorities = &priority};
    VkPhysicalDeviceFeatures flags = {0};
    VkPhysicalDeviceSynchronization2Features sync = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES, .synchronization2 = VK_TRUE};
    VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                             .pNext = &sync,
                             .pEnabledFeatures = &flags,
                             .queueCreateInfoCount = 1,
                             .pQueueCreateInfos = &qi};
    VkDevice d;
    CHECK(vkCreateDevice(gpu, &dc, NULL, &d));
    VkQueue queue;
    vkGetDeviceQueue(d, family, 0, &queue);
    VkDescriptorSetLayoutBinding binding = {.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
                                            .descriptorCount = 1,
                                            .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayoutBinding bindings[] = {binding, binding};
    bindings[1].binding = 1;
    bindings[1].descriptorType = VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER;
    VkDescriptorSetLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                          .bindingCount = 2,
                                          .pBindings = bindings};
    VkDescriptorSetLayout set;
    CHECK(vkCreateDescriptorSetLayout(d, &li, NULL, &set));
    VkPushConstantRange push = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 12};
    VkPipelineLayoutCreateInfo pl = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
                                     .pushConstantRangeCount = 1,
                                     .pPushConstantRanges = &push,
                                     .setLayoutCount = 1,
                                     .pSetLayouts = &set};
    VkPipelineLayout layout;
    CHECK(vkCreatePipelineLayout(d, &pl, NULL, &layout));
    FILE *fp = fopen(argv[1], "rb");
    if (!fp || fseek(fp, 0, SEEK_END))
        return 6;
    long len = ftell(fp);
    if (len <= 0 || len % 4 || len > 65536)
        return 7;
    rewind(fp);
    uint32_t *code = malloc(len);
    if (!code || fread(code, len, 1, fp) != 1)
        return 8;
    fclose(fp);
    VkShaderModuleCreateInfo mi = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .pCode = code, .codeSize = len};
    VkShaderModule module;
    CHECK(vkCreateShaderModule(d, &mi, NULL, &module));
    free(code);
    VkComputePipelineCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
                                      .layout = layout,
                                      .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                                                .stage = VK_SHADER_STAGE_COMPUTE_BIT,
                                                .pName = "main",
                                                .module = module}};
    VkPipeline pipeline;
    if (!q[family].timestampValidBits || !props.limits.timestampComputeAndGraphics)
        return 9;
    uint64_t mask = UINT64_MAX >> (64 - q[family].timestampValidBits);
    VkQueryPoolCreateInfo qo = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
                                .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                .queryCount = 2};
    VkQueryPool qp;
    CHECK(vkCreateQueryPool(d, &qo, NULL, &qp));
    CHECK(vkCreateComputePipelines(d, VK_NULL_HANDLE, 1, &ci, NULL, &pipeline));
    unsigned errors = 0, checked = 0;
    const unsigned reserved = 0;
    const unsigned pairs = software ? 1 : 15;
    const unsigned groups = software ? 8 : 12288;
    const unsigned capacity = groups * 64;
    const unsigned row_masks[] = {31,4095};
    for (unsigned n = 0; n < sizeof(row_masks) / sizeof(*row_masks); ++n) {
        const VkDeviceSize size = capacity * sizeof(uint32_t);
        const VkDeviceSize input = (row_masks[n] + 1u) * width * 16u;
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                                 .size = size + input,
                                 .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT | VK_BUFFER_USAGE_UNIFORM_TEXEL_BUFFER_BIT,
                                 .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
        VkBuffer buffer;
        CHECK(vkCreateBuffer(d, &bi, NULL, &buffer));
        VkMemoryRequirements req;
        VkPhysicalDeviceMemoryProperties mem;
        vkGetBufferMemoryRequirements(d, buffer, &req);
        vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
        uint32_t type = 0;
        const VkMemoryPropertyFlags required =
            VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
        for (; type < mem.memoryTypeCount; ++type)
            if ((req.memoryTypeBits & (1u << type)) &&
                (mem.memoryTypes[type].propertyFlags & required) == required)
                break;
        if (type == mem.memoryTypeCount)
            return 9;
        VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                                   .allocationSize = req.size,
                                   .memoryTypeIndex = type};
        VkDeviceMemory memory;
        CHECK(vkAllocateMemory(d, &ai, NULL, &memory));
        CHECK(vkBindBufferMemory(d, buffer, memory, 0));
        void *map;
        CHECK(vkMapMemory(d, memory, 0, size + input, 0, &map));
        uint32_t *values = map;
        for (uint32_t i = 0; i < input / sizeof(uint32_t); ++i)
            values[capacity + i] = make_value(i);
        VkBufferViewCreateInfo vi = {.sType = VK_STRUCTURE_TYPE_BUFFER_VIEW_CREATE_INFO, .buffer = buffer,
                                     .format = VK_FORMAT_R32G32B32A32_UINT, .offset = size, .range = input};
        VkBufferView view;
        CHECK(vkCreateBufferView(d, &vi, NULL, &view));
        VkDescriptorPoolSize count[] = {{VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1},
                                        {VK_DESCRIPTOR_TYPE_UNIFORM_TEXEL_BUFFER, 1}};
        VkDescriptorPoolCreateInfo dpi = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                          .maxSets = 1,
                                          .poolSizeCount = 2,
                                          .pPoolSizes = count};
        VkDescriptorPool pool;
        CHECK(vkCreateDescriptorPool(d, &dpi, NULL, &pool));
        VkDescriptorSetAllocateInfo dai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                                           .descriptorPool = pool,
                                           .descriptorSetCount = 1,
                                           .pSetLayouts = &set};
        VkDescriptorSet ds;
        CHECK(vkAllocateDescriptorSets(d, &dai, &ds));
        VkDescriptorBufferInfo buf = {buffer, 0, size};
        VkWriteDescriptorSet wr = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
                                   .dstSet = ds,
                                   .descriptorType = count[0].type,
                                   .descriptorCount = 1,
                                   .pBufferInfo = &buf};
        VkWriteDescriptorSet writes[] = {wr, wr};
        writes[1].dstBinding = 1;
        writes[1].descriptorType = count[1].type;
        writes[1].pBufferInfo = NULL;
        writes[1].pTexelBufferView = &view;
        vkUpdateDescriptorSets(d, 2, writes, 0, NULL);
#ifdef CHECK_ONLY
        return 0;
#endif
        VkCommandPoolCreateInfo cp = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                      .queueFamilyIndex = family};
        VkCommandPool commands;
        CHECK(vkCreateCommandPool(d, &cp, NULL, &commands));
        VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                           .commandPool = commands,
                                           .commandBufferCount = 2};
        VkCommandBuffer cmd[2];
        CHECK(vkAllocateCommandBuffers(d, &cai, cmd));
        VkFence fence;
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        CHECK(vkCreateFence(d, &fi, NULL, &fence));
        for (unsigned alternate = 0; alternate < 2; ++alternate) {
            VkCommandBuffer c = cmd[alternate];
            VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
            CHECK(vkBeginCommandBuffer(c, &begin));
            vkCmdResetQueryPool(c, qp, 0, 2);
            vkCmdBindDescriptorSets(c, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &ds, 0, NULL);
            vkCmdBindPipeline(c, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
            uint32_t pc[] = {row_masks[n], alternate ? 7u : 1u, reserved};
            vkCmdPushConstants(c, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(pc), pc);
            vkCmdWriteTimestamp(c, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, qp, 0);
            vkCmdDispatch(c, groups, 1, 1);
            VkMemoryBarrier2 m = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,
                                   .srcStageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT,
                                   .srcAccessMask = VK_ACCESS_2_SHADER_WRITE_BIT,
                                   .dstStageMask = VK_PIPELINE_STAGE_2_HOST_BIT,
                                   .dstAccessMask = VK_ACCESS_2_HOST_READ_BIT};
            VkDependencyInfo dep = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO,
                                     .memoryBarrierCount = 1, .pMemoryBarriers = &m};
            vkCmdPipelineBarrier2(c, &dep);
            vkCmdWriteTimestamp(c, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, qp, 1);
            CHECK(vkEndCommandBuffer(c));
        }
        for (unsigned pass = 0; pass < pairs * 2; ++pass) {
            unsigned alternate = (pass ^ (pass >> 1)) & 1u;
            VkSubmitInfo sub = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
                                .commandBufferCount = 1,
                                .pCommandBuffers = &cmd[alternate]};
            CHECK(vkResetFences(d, 1, &fence));
            unsigned long long start = now();
            CHECK(vkQueueSubmit(queue, 1, &sub, fence));
            CHECK(vkWaitForFences(d, 1, &fence, VK_TRUE, 5000000000ull));
            unsigned long long end = now();
            uint64_t ts[2];
            CHECK(vkGetQueryPoolResults(d, qp, 0, 2, sizeof(ts), ts, sizeof(*ts), VK_QUERY_RESULT_64_BIT));
            printf("%u %u %u %llu %llu %.0f\n", row_masks[n], pass, alternate ? 7u : 1u, start, end,
                   ((ts[1] - ts[0]) & mask) * (double)props.limits.timestampPeriod);
            if (software || pass >= pairs * 2 - 2) {
                for (unsigned i = 0; i < capacity; ++i) {
                    uint32_t expected = answer(i, row_masks[n], alternate ? 7u : 1u, width);
                    if (values[i] != expected) {
                        if (!errors)
                            fprintf(stderr, "bad=%u got=%u expected=%u\n", i, values[i], expected);
                        ++errors;
                    }
                    ++checked;
                }
            }
        }
        vkDestroyFence(d, fence, NULL);
        vkDestroyCommandPool(d, commands, NULL);
        vkDestroyDescriptorPool(d, pool, NULL);
        vkUnmapMemory(d, memory);
        vkDestroyBufferView(d, view, NULL);
        vkDestroyBuffer(d, buffer, NULL);
        vkFreeMemory(d, memory, NULL);
    }
    vkDestroyQueryPool(d, qp, NULL);
    vkDestroyPipeline(d, pipeline, NULL);
    vkDestroyShaderModule(d, module, NULL);
    vkDestroyPipelineLayout(d, layout, NULL);
    vkDestroyDescriptorSetLayout(d, set, NULL);
    vkDestroyDevice(d, NULL);
    vkDestroyInstance(instance, NULL);
    printf("checked=%u errors=%u\n", checked, errors);
    return errors ? 1 : 0;
}

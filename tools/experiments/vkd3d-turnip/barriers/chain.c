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

static uint32_t input(uint32_t i, unsigned pass)
{
    uint32_t v = i * 0x9e3779b9u + pass * 0x8da6b343u;
    return v ^ (v >> 16);
}

int main(int argc, char **argv)
{
    if (argc != 3 && (argc != 4 || strcmp(argv[3], "warm")))
        return 2;
    int software = !strcmp(argv[2], "software");
    if (!software && strcmp(argv[2], "device"))
        return 2;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName = "DD barrier chain",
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
    if (!software) {
        VkPhysicalDeviceFeatures available;
        vkGetPhysicalDeviceFeatures(gpu, &available);
        if (!available.sparseBinding || !available.sparseResidencyAliased)
            return 10;
        flags.sparseBinding = flags.sparseResidencyAliased = VK_TRUE;
    }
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
    VkDescriptorSetLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                          .bindingCount = 1,
                                          .pBindings = &binding};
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
    const unsigned steps = software ? 8 : 256;
    const unsigned pairs = software ? 2 : 80;
    const unsigned sizes[] = {1, 32, 512, 4096};
    for (unsigned n = 0; n < sizeof(sizes) / sizeof(*sizes); ++n) {
        const unsigned groups = sizes[n], half = groups * 64, words = half * 2;
        const unsigned lead = argc == 4 && groups < 4096 ? (software ? 2 : 48) : 0;
        const unsigned capacity = lead ? 2 * 4096 * 64 : words;
        const VkDeviceSize size = capacity * sizeof(uint32_t);
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                                 .size = size,
                                 .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT,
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
        CHECK(vkMapMemory(d, memory, 0, size, 0, &map));
        uint32_t *values = map;
        VkDescriptorPoolSize count = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
        VkDescriptorPoolCreateInfo dpi = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                          .maxSets = 1,
                                          .poolSizeCount = 1,
                                          .pPoolSizes = &count};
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
                                   .descriptorType = count.type,
                                   .descriptorCount = 1,
                                   .pBufferInfo = &buf};
        vkUpdateDescriptorSets(d, 1, &wr, 0, NULL);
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
        for (unsigned i = 0; i < capacity; ++i)
            values[i] = input(i, 1);
        for (unsigned scoped = 0; scoped < 2; ++scoped) {
            VkCommandBuffer c = cmd[scoped];
            VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
            CHECK(vkBeginCommandBuffer(c, &begin));
            vkCmdResetQueryPool(c, qp, 0, 2);
            vkCmdBindDescriptorSets(c, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &ds, 0, NULL);
            vkCmdBindPipeline(c, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
            for (unsigned j = 0; j < lead + steps; ++j) {
                if (j == lead) {
                    vkCmdWriteTimestamp(
                        c, lead ? VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                        qp, 0);
                    if (lead)
                        vkCmdPipelineBarrier(c, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT,
                                             VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, 0, 0, NULL, 0, NULL, 0,
                                             NULL);
                }
                /* Two reversals with zero increment restore the entire first half. */
                unsigned run = j < lead ? 4096 : groups;
                uint32_t pc[] = {run * 64, (j & 1u) * run * 64, j < lead ? 0 : j - lead + 1};
                vkCmdPushConstants(c, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(pc), pc);
                vkCmdDispatch(c, run, 1, 1);
                int last = j + 1 == lead + steps;
                VkAccessFlags2 access = VK_ACCESS_2_SHADER_READ_BIT | VK_ACCESS_2_SHADER_WRITE_BIT;
                VkMemoryBarrier2 m = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER_2,
                                      .srcStageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT,
                                      .srcAccessMask = access,
                                      .dstStageMask = VK_PIPELINE_STAGE_2_COMPUTE_SHADER_BIT |
                                                      (last ? VK_PIPELINE_STAGE_2_HOST_BIT : 0),
                                      .dstAccessMask = access | (last ? VK_ACCESS_2_HOST_READ_BIT : 0)};
                VkBufferMemoryBarrier2 b = {.sType = VK_STRUCTURE_TYPE_BUFFER_MEMORY_BARRIER_2,
                                            .srcStageMask = m.srcStageMask,
                                            .srcAccessMask = m.srcAccessMask,
                                            .dstStageMask = m.dstStageMask,
                                            .dstAccessMask = m.dstAccessMask,
                                            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                            .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                            .buffer = buffer,
                                            .offset = 0,
                                            .size = size};
                VkDependencyInfo dep = {.sType = VK_STRUCTURE_TYPE_DEPENDENCY_INFO};
                if (scoped && j >= lead && !last) {
                    dep.bufferMemoryBarrierCount = 1;
                    dep.pBufferMemoryBarriers = &b;
                } else {
                    dep.memoryBarrierCount = 1;
                    dep.pMemoryBarriers = &m;
                }
                vkCmdPipelineBarrier2(c, &dep);
            }
            vkCmdWriteTimestamp(c, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, qp, 1);
            CHECK(vkEndCommandBuffer(c));
        }
        for (unsigned pass = 0; pass < pairs * 2; ++pass) {
            unsigned scoped = (pass ^ (pass >> 1)) & 1u;
            VkSubmitInfo sub = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
                                .commandBufferCount = 1,
                                .pCommandBuffers = &cmd[scoped]};
            CHECK(vkResetFences(d, 1, &fence));
            unsigned long long start = now();
            CHECK(vkQueueSubmit(queue, 1, &sub, fence));
            CHECK(vkWaitForFences(d, 1, &fence, VK_TRUE, 5000000000ull));
            unsigned long long end = now();
            uint64_t ts[2];
            CHECK(vkGetQueryPoolResults(d, qp, 0, 2, sizeof(ts), ts, sizeof(*ts), VK_QUERY_RESULT_64_BIT));
            printf("%u %u %u %llu %llu %.0f\n", groups, pass, scoped, start, end,
                   ((ts[1] - ts[0]) & mask) * (double)props.limits.timestampPeriod);
            if (software || pass < 2 || pass >= pairs * 2 - 2) {
                const uint32_t sum = (pass + 1) * (steps * (steps + 1) / 2);
                for (unsigned i = 0; i < words; ++i) {
                    const uint32_t expected =
                        i < half ? input(i, 1) + sum : input(words - 1 - i, 1) + sum - steps;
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

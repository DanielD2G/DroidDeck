#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vulkan/vulkan.h>

#define CHECK(cmd) do { VkResult r = (cmd); if (r != VK_SUCCESS) { \
    fprintf(stderr, "line %d: %s = %d\n", __LINE__, #cmd, r); return 2; } } while (0)

static uint32_t calc(uint32_t x, int fp)
{
    if (fp == 2) return (142u - (x & 31u)) << 23;
    if (fp) {
        float f = x & 65535u;
        for (unsigned i = 32768; i >= 256; i /= 2) {
            f -= i;
            if (f < 0) f = -f;
        }
        memcpy(&x, &f, sizeof(x));
        return x;
    }

    x = (x + 7) ^ 33;
    x = (x + 5) ^ 17;
    x = (x + 13) ^ 7;
    return (x + 9) ^ 5;
}

static uint32_t input(uint32_t i, unsigned pass)
{
    uint32_t v = i * 0x9e3779b9u + pass * 0x8da6b343u;
    return v ^ (v >> 16);
}

int main(int argc, char **argv)
{
    if (argc != 4 || (strcmp(argv[3], "reciprocal") && strcmp(argv[3], "fp") && strcmp(argv[3], "raw"))) return 2;
    int fp_test = !strcmp(argv[3], "reciprocal") ? 2 : !strcmp(argv[3], "fp");
    int compile = !strcmp(argv[2], "compile");
    int software = !strcmp(argv[2], "software");
    if (!compile && !software && strcmp(argv[2], "verify")) return 2;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName = "DD arithmetic check",
                             .apiVersion = VK_API_VERSION_1_2};
    VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&ic, NULL, &instance));
    uint32_t n = 1;
    VkPhysicalDevice gpu;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    if (n != 1) return 3;
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    printf("device=%s vendor=%x id=%x\n", props.deviceName, props.vendorID, props.deviceID);
    if (software ? props.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU :
        (props.deviceID != 0x44050a31 || props.vendorID != 0x5143)) return 4;
    VkQueueFamilyProperties q[16];
    n = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &n, q);
    uint32_t family = 0;
    while (family < n && !(q[family].queueFlags & VK_QUEUE_COMPUTE_BIT)) ++family;
    if (family == n) return 5;
    float priority = 0.5f;
    VkDeviceQueueCreateInfo qi = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = family, .queueCount = 1, .pQueuePriorities = &priority};
    VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi};
    VkDevice d;
    CHECK(vkCreateDevice(gpu, &dc, NULL, &d));
    VkQueue queue;
    vkGetDeviceQueue(d, family, 0, &queue);
    VkDescriptorSetLayoutBinding binding = {.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        .descriptorCount = 1, .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayoutCreateInfo li = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
        .bindingCount = 1, .pBindings = &binding};
    VkDescriptorSetLayout set;
    CHECK(vkCreateDescriptorSetLayout(d, &li, NULL, &set));
    VkPipelineLayoutCreateInfo pl = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
        .setLayoutCount = 1, .pSetLayouts = &set};
    VkPipelineLayout layout;
    CHECK(vkCreatePipelineLayout(d, &pl, NULL, &layout));
    FILE *fp = fopen(argv[1], "rb");
    if (!fp || fseek(fp, 0, SEEK_END)) return 6;
    long len = ftell(fp);
    if (len <= 0 || len % 4 || len > 65536) return 7;
    rewind(fp);
    uint32_t *code = malloc(len);
    if (!code || fread(code, len, 1, fp) != 1) return 8;
    fclose(fp);
    VkShaderModuleCreateInfo mi = {.sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
        .pCode = code, .codeSize = len};
    VkShaderModule module;
    CHECK(vkCreateShaderModule(d, &mi, NULL, &module));
    free(code);
    VkComputePipelineCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .layout = layout, .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
        .stage = VK_SHADER_STAGE_COMPUTE_BIT, .pName = "main", .module = module}};
    VkPipeline pipeline;
    CHECK(vkCreateComputePipelines(d, VK_NULL_HANDLE, 1, &ci, NULL, &pipeline));
    unsigned errors = 0, checked = 0;
    if (!compile) {
        enum { size = 65536 * sizeof(uint32_t) };
        VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
            .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT, .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
        VkBuffer buffer;
        CHECK(vkCreateBuffer(d, &bi, NULL, &buffer));
        VkMemoryRequirements req;
        VkPhysicalDeviceMemoryProperties mem;
        vkGetBufferMemoryRequirements(d, buffer, &req);
        vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
        uint32_t type = 0;
        const VkMemoryPropertyFlags required = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                              VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
        for (; type < mem.memoryTypeCount; ++type)
            if ((req.memoryTypeBits & (1u << type)) &&
                (mem.memoryTypes[type].propertyFlags & required) == required) break;
        if (type == mem.memoryTypeCount) return 9;
        VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
            .allocationSize = req.size, .memoryTypeIndex = type};
        VkDeviceMemory memory;
        CHECK(vkAllocateMemory(d, &ai, NULL, &memory));
        CHECK(vkBindBufferMemory(d, buffer, memory, 0));
        void *map;
        CHECK(vkMapMemory(d, memory, 0, size, 0, &map));
        uint32_t *values = map;
        VkDescriptorPoolSize count = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
        VkDescriptorPoolCreateInfo dpi = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
            .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &count};
        VkDescriptorPool pool;
        CHECK(vkCreateDescriptorPool(d, &dpi, NULL, &pool));
        VkDescriptorSetAllocateInfo dai = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
            .descriptorPool = pool, .descriptorSetCount = 1, .pSetLayouts = &set};
        VkDescriptorSet ds;
        CHECK(vkAllocateDescriptorSets(d, &dai, &ds));
        VkDescriptorBufferInfo buf = {buffer, 0, size};
        VkWriteDescriptorSet wr = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
            .dstSet = ds, .descriptorType = count.type, .descriptorCount = 1, .pBufferInfo = &buf};
        vkUpdateDescriptorSets(d, 1, &wr, 0, NULL);
        VkCommandPoolCreateInfo cp = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
            .queueFamilyIndex = family};
        VkCommandPool commands;
        CHECK(vkCreateCommandPool(d, &cp, NULL, &commands));
        VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
            .commandPool = commands, .commandBufferCount = 1};
        VkCommandBuffer cmd;
        CHECK(vkAllocateCommandBuffers(d, &cai, &cmd));
        VkFence fence;
        VkFenceCreateInfo fi = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        CHECK(vkCreateFence(d, &fi, NULL, &fence));
        const unsigned cases[] = {1, 2, 7, 31, 127, 256, 512, 1024};
        for (unsigned pass = 0; pass < sizeof(cases) / sizeof(cases[0]); pass++) {
            unsigned groups = cases[pass];
            for (unsigned i = 0; i < size / sizeof(*values); ++i) values[i] = input(i, pass);
            CHECK(vkResetCommandPool(d, commands, 0));
            VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
            CHECK(vkBeginCommandBuffer(cmd, &begin));
            vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
            vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &ds, 0, NULL);
            vkCmdDispatch(cmd, groups, 1, 1);
            VkMemoryBarrier mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT, .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
            vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                                 0, 1, &mb, 0, NULL, 0, NULL);
            CHECK(vkEndCommandBuffer(cmd));
            VkSubmitInfo sub = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
                .commandBufferCount = 1, .pCommandBuffers = &cmd};
            CHECK(vkResetFences(d, 1, &fence));
            CHECK(vkQueueSubmit(queue, 1, &sub, fence));
            CHECK(vkWaitForFences(d, 1, &fence, VK_TRUE, 3000000000ull));
            unsigned mismatches = 0;
            for (unsigned i = 0; i < size / sizeof(*values); ++i) {
                uint32_t x = input(i, pass);
                uint32_t expected = i < groups * 64 ? calc(x, fp_test) : x;
                if (values[i] != expected) {
                    if (mismatches++ == 0) printf("groups=%u i=%u actual=%08x expected=%08x\n",
                                                   groups, i, values[i], expected);
                }
            }
            checked += groups * 64;
            errors += mismatches;
            printf("groups=%u errors=%u\n", groups, mismatches);
        }
        vkDestroyFence(d, fence, NULL);
        vkDestroyCommandPool(d, commands, NULL);
        vkDestroyDescriptorPool(d, pool, NULL);
        vkUnmapMemory(d, memory);
        vkDestroyBuffer(d, buffer, NULL);
        vkFreeMemory(d, memory, NULL);
    }
    vkDestroyPipeline(d, pipeline, NULL);
    vkDestroyShaderModule(d, module, NULL);
    vkDestroyPipelineLayout(d, layout, NULL);
    vkDestroyDescriptorSetLayout(d, set, NULL);
    vkDestroyDevice(d, NULL);
    vkDestroyInstance(instance, NULL);
    printf("checked=%u errors=%u\n", checked, errors);
    return errors ? 1 : 0;
}

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define CHECK(expr)                                                                                        \
    do {                                                                                                   \
        VkResult r = (expr);                                                                               \
        if (r != VK_SUCCESS) {                                                                             \
            fprintf(stderr, "%s = %d\n", #expr, r);                                                        \
            exit(1);                                                                                       \
        }                                                                                                  \
    } while (0)

static double now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return 1e9 * t.tv_sec + t.tv_nsec;
}

#ifdef DD_INSPECT
extern void inspect_packets(VkCommandBuffer handle, VkBuffer buffer, VkDeviceSize offset);
#endif

static void record(VkDevice device, unsigned family, VkPipeline pipeline, VkPipelineLayout layout,
                   VkDescriptorSetLayout set) {
    VkDescriptorPoolSize size = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
    VkDescriptorPoolCreateInfo pool_info = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                            .maxSets = 1,
                                            .poolSizeCount = 1,
                                            .pPoolSizes = &size};
    VkDescriptorPool pool;
    CHECK(vkCreateDescriptorPool(device, &pool_info, NULL, &pool));
    VkDescriptorSetAllocateInfo alloc = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                                         .descriptorPool = pool,
                                         .descriptorSetCount = 1,
                                         .pSetLayouts = &set};
    VkDescriptorSet ds;
    CHECK(vkAllocateDescriptorSets(device, &alloc, &ds));
    VkBufferCreateInfo buffer_info = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
                                      .size = 65552,
                                      .usage = VK_BUFFER_USAGE_STORAGE_BUFFER_BIT |
                                               VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT};
    VkBuffer buffer;
    CHECK(vkCreateBuffer(device, &buffer_info, NULL, &buffer));
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(device, buffer, &req);
    VkMemoryAllocateInfo mem_info = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
                                     .allocationSize = req.size,
                                     .memoryTypeIndex = __builtin_ctz(req.memoryTypeBits)};
    VkDeviceMemory mem;
    CHECK(vkAllocateMemory(device, &mem_info, NULL, &mem));
    CHECK(vkBindBufferMemory(device, buffer, mem, 0));
    VkDescriptorBufferInfo bi = {buffer, 0, VK_WHOLE_SIZE};
    VkWriteDescriptorSet write = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
                                  .dstSet = ds,
                                  .descriptorType = size.type,
                                  .descriptorCount = 1,
                                  .pBufferInfo = &bi};
    vkUpdateDescriptorSets(device, 1, &write, 0, NULL);
    VkCommandPoolCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                  .queueFamilyIndex = family};
    VkCommandPool commands;
    CHECK(vkCreateCommandPool(device, &ci, NULL, &commands));
    VkCommandBufferAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                      .commandPool = commands,
                                      .commandBufferCount = 1};
    VkCommandBuffer cmd;
    CHECK(vkAllocateCommandBuffers(device, &ai, &cmd));
    VkCommandBufferBeginInfo begin = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    const int packets = getenv("DD_PACKETS") != NULL;
    const int indirect = getenv("DD_INDIRECT") != NULL;
    const char *grid = packets ? getenv("DD_GRID") : NULL;
    const int count = packets ? 8 : 8192;
    const VkDeviceSize offset = getenv("DD_ALIGNED") ? 65536 : 65540;
    for (int pass = 0; pass < (packets ? 1 : 21); pass++) {
        CHECK(vkResetCommandPool(device, commands, 0));
        CHECK(vkBeginCommandBuffer(cmd, &begin));
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
        vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &ds, 0, NULL);
        double start = now();
        for (uint32_t i = 0; i < count; i++) {
            uint32_t pc[4] = {i, 1, 2, 3};
            vkCmdPushConstants(cmd, layout, VK_SHADER_STAGE_COMPUTE_BIT, 0, sizeof(pc), pc);
            if (grid && !strcmp(grid, "rebind") && i == 4)
                vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipeline);
            if (indirect || (grid && !strcmp(grid, "mixed") && i == 4))
                vkCmdDispatchIndirect(cmd, buffer, offset);
            else if (grid && !strcmp(grid, "change"))
                vkCmdDispatch(cmd, 1 + (i & 1), 1, 1);
            else
                vkCmdDispatch(cmd, 1, 1, 1);
        }
        double ns = (now() - start) / count;
        CHECK(vkEndCommandBuffer(cmd));
#ifdef DD_INSPECT
        if (packets)
            inspect_packets(cmd, buffer, offset);
#endif
        if (pass > 0)
            printf("record_ns %.3f\n", ns);
    }
    vkDestroyCommandPool(device, commands, NULL);
    vkDestroyDescriptorPool(device, pool, NULL);
    vkDestroyBuffer(device, buffer, NULL);
    vkFreeMemory(device, mem, NULL);
}

int main(int argc, char **argv) {
    if (argc < 3)
        return 2;
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .pApplicationName = "DDProbe",
                             .apiVersion = VK_API_VERSION_1_2};
    VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&ic, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t n = 1;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    if (n != 1)
        return 3;
    VkPhysicalDeviceProperties properties;
    vkGetPhysicalDeviceProperties(gpu, &properties);
    if (properties.deviceID != 0x44050a31 || properties.vendorID != 0x5143)
        return 4;
    uint32_t family = 0;
    VkQueueFamilyProperties queues[16];
    n = 16;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &n, queues);
    while (family < n && !(queues[family].queueFlags & VK_QUEUE_COMPUTE_BIT))
        ++family;
    if (family == n)
        return 5;
    float priority = 1;
    VkDeviceQueueCreateInfo q = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                 .queueFamilyIndex = family,
                                 .queueCount = 1,
                                 .pQueuePriorities = &priority};
    const char *ext = VK_KHR_PIPELINE_EXECUTABLE_PROPERTIES_EXTENSION_NAME;
    VkPhysicalDevicePipelineExecutablePropertiesFeaturesKHR features = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PIPELINE_EXECUTABLE_PROPERTIES_FEATURES_KHR,
        .pipelineExecutableInfo = VK_TRUE};
#ifdef DD_PARTIAL_SSBO
    VkPhysicalDeviceDescriptorIndexingFeatures indexing = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_INDEXING_FEATURES,
        .descriptorBindingPartiallyBound = VK_TRUE};
    features.pNext = &indexing;
#endif
    VkPhysicalDeviceFeatures core = {.shaderStorageImageExtendedFormats = VK_TRUE};
    VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                             .pNext = &features,
                             .pEnabledFeatures = &core,
                             .queueCreateInfoCount = 1,
                             .pQueueCreateInfos = &q,
                             .enabledExtensionCount = 1,
                             .ppEnabledExtensionNames = &ext};
    VkDevice d;
    CHECK(vkCreateDevice(gpu, &dc, NULL, &d));
    PFN_vkGetPipelineExecutableStatisticsKHR stats =
        (PFN_vkGetPipelineExecutableStatisticsKHR)vkGetDeviceProcAddr(
            d, "vkGetPipelineExecutableStatisticsKHR");
    if (!stats)
        return 6;
    VkDescriptorSetLayoutBinding bindings[32];
    if (argc - 2 > 32)
        return 7;
    for (int i = 2; i < argc; i++) {
        unsigned binding, type;
        if (sscanf(argv[i], "%u:%u", &binding, &type) != 2)
            return 8;
        bindings[i - 2] =
            (VkDescriptorSetLayoutBinding){binding, type, 1, VK_SHADER_STAGE_COMPUTE_BIT, NULL};
    }
    VkDescriptorSetLayoutCreateInfo layout_info = {.sType =
                                                       VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                                   .bindingCount = argc - 2,
                                                   .pBindings = bindings};
#ifdef DD_PARTIAL_SSBO
    VkDescriptorBindingFlags flags[32] = {VK_DESCRIPTOR_BINDING_PARTIALLY_BOUND_BIT};
    VkDescriptorSetLayoutBindingFlagsCreateInfo info_flags = {
        .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_BINDING_FLAGS_CREATE_INFO,
        .bindingCount = argc - 2,
        .pBindingFlags = flags};
    layout_info.pNext = &info_flags;
#endif
    VkDescriptorSetLayout set;
    CHECK(vkCreateDescriptorSetLayout(d, &layout_info, NULL, &set));
    VkPushConstantRange pc = {VK_SHADER_STAGE_COMPUTE_BIT, 0, 128};
    VkPipelineLayoutCreateInfo pl = {.sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
                                     .setLayoutCount = 1,
                                     .pSetLayouts = &set,
                                     .pushConstantRangeCount = 1,
                                     .pPushConstantRanges = &pc};
    VkPipelineLayout layout;
    CHECK(vkCreatePipelineLayout(d, &pl, NULL, &layout));
    FILE *fp = fopen(argv[1], "rb");
    if (!fp || fseek(fp, 0, SEEK_END))
        return 9;
    long len = ftell(fp);
    if (len <= 0 || len % 4)
        return 10;
    rewind(fp);
    uint32_t *code = malloc(len);
    if (!code || fread(code, len, 1, fp) != 1)
        return 11;
    fclose(fp);
    VkShaderModuleCreateInfo module_info = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .codeSize = len, .pCode = code};
    VkShaderModule module;
    CHECK(vkCreateShaderModule(d, &module_info, NULL, &module));
    free(code);
    VkComputePipelineCreateInfo create = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO,
        .flags = VK_PIPELINE_CREATE_CAPTURE_STATISTICS_BIT_KHR |
                 (getenv("DD_BASE") ? VK_PIPELINE_CREATE_DISPATCH_BASE_BIT : 0),
        .layout = layout,
        .stage = {.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                  .stage = VK_SHADER_STAGE_COMPUTE_BIT,
                  .pName = "main",
                  .module = module}};
    VkPipeline pipeline;
    double start = now();
    CHECK(vkCreateComputePipelines(d, VK_NULL_HANDLE, 1, &create, NULL, &pipeline));
    printf("compileNs=%llu\n", (unsigned long long)(now() - start));
    VkPipelineExecutableInfoKHR info = {.sType = VK_STRUCTURE_TYPE_PIPELINE_EXECUTABLE_INFO_KHR,
                                        .pipeline = pipeline};
    CHECK(stats(d, &info, &n, NULL));
    VkPipelineExecutableStatisticKHR *values = calloc(n, sizeof(*values));
    if (!values || !n)
        return 12;
    for (uint32_t i = 0; i < n; i++)
        values[i].sType = VK_STRUCTURE_TYPE_PIPELINE_EXECUTABLE_STATISTIC_KHR;
    CHECK(stats(d, &info, &n, values));
    for (uint32_t i = 0; i < n; i++)
        printf("%s=%llu\n", values[i].name, (unsigned long long)values[i].value.u64);
    free(values);
    if (getenv("DD_RECORD") && argc == 3 && !strcmp(argv[2], "0:7"))
        record(d, family, pipeline, layout, set);
    vkDestroyPipeline(d, pipeline, NULL);
    vkDestroyShaderModule(d, module, NULL);
    vkDestroyPipelineLayout(d, layout, NULL);
    vkDestroyDescriptorSetLayout(d, set, NULL);
    vkDestroyDevice(d, NULL);
    vkDestroyInstance(instance, NULL);
}

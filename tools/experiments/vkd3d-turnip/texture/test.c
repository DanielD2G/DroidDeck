#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <vulkan/vulkan.h>
#define CK(x)                                                                                              \
    do {                                                                                                   \
        VkResult status = (x);                                                                             \
        if (status) {                                                                                      \
            fprintf(stderr, "%s: %d\n", #x, status);                                                       \
            exit(2);                                                                                       \
        }                                                                                                  \
    } while (0)
#define ST(typ) .sType = VK_STRUCTURE_TYPE_##typ
static VkDevice d;
static VkShaderModule shader(const char *path) {
    uint32_t bytes[65536];
    FILE *f = fopen(path, "rb");
    if (!f)
        exit(3);
    size_t len = fread(bytes, 1, sizeof bytes, f);
    if (!feof(f) || !len || len % 4)
        exit(3);
    fclose(f);
    VkShaderModule s;
    CK(vkCreateShaderModule(
        d, &(VkShaderModuleCreateInfo){ST(SHADER_MODULE_CREATE_INFO), .pCode = bytes, .codeSize = len}, 0,
        &s));
    return s;
}
#include <string.h>
static VkPhysicalDevice gpu;
static VkDeviceMemory alloc(VkMemoryRequirements r, VkMemoryPropertyFlags flags) {
    VkPhysicalDeviceMemoryProperties p;
    vkGetPhysicalDeviceMemoryProperties(gpu, &p);
    for (unsigned i = 0; i < p.memoryTypeCount; i++) {
        if ((r.memoryTypeBits & (1u << i)) && (p.memoryTypes[i].propertyFlags & flags) == flags) {
            VkDeviceMemory mem;
            CK(vkAllocateMemory(d,
                                &(VkMemoryAllocateInfo){ST(MEMORY_ALLOCATE_INFO), .allocationSize = r.size,
                                                        .memoryTypeIndex = i},
                                NULL, &mem));
            return mem;
        }
    }
    exit(6);
}
enum { W = 512, H = 256, INPUT = 16384, OUTPUT = INPUT * 4, SIZE = OUTPUT + W * H * 4 };
static void report(VkPipeline pipeline) {
    PFN_vkGetPipelineExecutablePropertiesKHR properties =
        (PFN_vkGetPipelineExecutablePropertiesKHR)vkGetDeviceProcAddr(
            d, "vkGetPipelineExecutablePropertiesKHR");
    PFN_vkGetPipelineExecutableStatisticsKHR statistics =
        (PFN_vkGetPipelineExecutableStatisticsKHR)vkGetDeviceProcAddr(
            d, "vkGetPipelineExecutableStatisticsKHR");
    if (!properties || !statistics)
        exit(7);
    VkPipelineInfoKHR info = {ST(PIPELINE_INFO_KHR), .pipeline = pipeline};
    VkPipelineExecutablePropertiesKHR entries[8] = {0};
    uint32_t count = 8;
    for (unsigned i = 0; i < count; i++)
        entries[i].sType = VK_STRUCTURE_TYPE_PIPELINE_EXECUTABLE_PROPERTIES_KHR;
    CK(properties(d, &info, &count, entries));
    for (unsigned i = 0; i < count; i++) {
        if (!(entries[i].stages & VK_SHADER_STAGE_FRAGMENT_BIT))
            continue;
        VkPipelineExecutableInfoKHR exe = {ST(PIPELINE_EXECUTABLE_INFO_KHR), .pipeline = pipeline,
                                           .executableIndex = i};
        VkPipelineExecutableStatisticKHR stats[64] = {0};
        uint32_t n = 64;
        for (unsigned j = 0; j < n; j++)
            stats[j].sType = VK_STRUCTURE_TYPE_PIPELINE_EXECUTABLE_STATISTIC_KHR;
        CK(statistics(d, &exe, &n, stats));
        printf("fs");
        for (unsigned j = 0; j < n; j++) {
            if (stats[j].format == VK_PIPELINE_EXECUTABLE_STATISTIC_FORMAT_UINT64_KHR)
                printf("|%s=%llu", stats[j].name, (unsigned long long)stats[j].value.u64);
        }
        puts("");
        return;
    }
    exit(8);
}
int main(int argc, char **argv) {
    if (argc != 4)
        return 3;
    unsigned taps = atoi(argv[1]), mode = atoi(argv[2]), runs = atoi(argv[3]);
    if (!taps || taps > 64 || mode > 4096 || runs > 64)
        return 3;
    VkInstance instance;
    CK(vkCreateInstance(
        &(VkInstanceCreateInfo){ST(INSTANCE_CREATE_INFO),
                                .pApplicationInfo = &(VkApplicationInfo){ST(APPLICATION_INFO),
                                                                         .apiVersion = VK_API_VERSION_1_3}},
        NULL, &instance));
    uint32_t count = 1;
    CK(vkEnumeratePhysicalDevices(instance, &count, &gpu));
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    printf("device=%s taps=%u mode=%u\n", props.deviceName, taps, mode);
    if (props.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU &&
        (props.vendorID != 0x5143 || props.deviceID != 0x44050a31))
        return 3;
    if (!props.limits.timestampComputeAndGraphics)
        return 4;
    int hw = props.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU;
    const char *extension = VK_KHR_PIPELINE_EXECUTABLE_PROPERTIES_EXTENSION_NAME;
    VkPhysicalDevicePipelineExecutablePropertiesFeaturesKHR executable = {
        ST(PHYSICAL_DEVICE_PIPELINE_EXECUTABLE_PROPERTIES_FEATURES_KHR), .pipelineExecutableInfo = 1};
    VkPhysicalDeviceDynamicRenderingFeatures render = {ST(PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES),
                                                       .pNext = hw ? &executable : NULL,
                                                       .dynamicRendering = 1};
    CK(vkCreateDevice(
        gpu,
        &(VkDeviceCreateInfo){ST(DEVICE_CREATE_INFO), .pNext = &render, .enabledExtensionCount = hw,
                              .ppEnabledExtensionNames = hw ? &extension : NULL, .queueCreateInfoCount = 1,
                              .pQueueCreateInfos =
                                  &(VkDeviceQueueCreateInfo){ST(DEVICE_QUEUE_CREATE_INFO), .queueCount = 1,
                                                             .pQueuePriorities = (float[]){1}}},
        NULL, &d));
    VkQueue queue;
    vkGetDeviceQueue(d, 0, 0, &queue);
    VkBuffer buf;
    CK(vkCreateBuffer(
        d,
        &(VkBufferCreateInfo){ST(BUFFER_CREATE_INFO), .size = SIZE * 4,
                              .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT | VK_BUFFER_USAGE_TRANSFER_SRC_BIT},
        NULL, &buf));
    VkMemoryRequirements r;
    vkGetBufferMemoryRequirements(d, buf, &r);
    VkDeviceMemory mem =
        alloc(r, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    CK(vkBindBufferMemory(d, buf, mem, 0));
    uint32_t *map;
    CK(vkMapMemory(d, mem, 0, VK_WHOLE_SIZE, 0, (void **)&map));
    for (unsigned i = 0; i < SIZE; i++)
        map[i] = i * 0x9e3779b9u ^ 0xb315f461u;
    VkImage img;
    VkFormat fmt = VK_FORMAT_R32G32B32A32_UINT;
    CK(vkCreateImage(d,
                     &(VkImageCreateInfo){
                         ST(IMAGE_CREATE_INFO), .imageType = VK_IMAGE_TYPE_2D, .format = fmt,
                         .extent = {W, H, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = 1,
                         .usage = VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT},
                     NULL, &img));
    vkGetImageMemoryRequirements(d, img, &r);
    VkDeviceMemory im = alloc(r, 0);
    CK(vkBindImageMemory(d, img, im, 0));
    VkImageSubresourceRange sr = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};
    VkImageView view;
    CK(vkCreateImageView(d,
                         &(VkImageViewCreateInfo){ST(IMAGE_VIEW_CREATE_INFO), .image = img,
                                                  .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = fmt,
                                                  .subresourceRange = sr},
                         NULL, &view));
    VkImage tex;
    CK(vkCreateImage(
        d,
        &(VkImageCreateInfo){ST(IMAGE_CREATE_INFO), .imageType = VK_IMAGE_TYPE_2D, .format = fmt,
                             .extent = {128, 128, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = 1,
                             .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT},
        NULL, &tex));
    vkGetImageMemoryRequirements(d, tex, &r);
    VkDeviceMemory tm = alloc(r, 0);
    CK(vkBindImageMemory(d, tex, tm, 0));

    VkImageView texview;
    CK(vkCreateImageView(d,
                         &(VkImageViewCreateInfo){ST(IMAGE_VIEW_CREATE_INFO), .image = tex,
                                                  .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = fmt,
                                                  .subresourceRange = sr},
                         NULL, &texview));
    VkSampler sampler;
    CK(vkCreateSampler(d,
                       &(VkSamplerCreateInfo){ST(SAMPLER_CREATE_INFO), .magFilter = VK_FILTER_NEAREST,
                                              .minFilter = VK_FILTER_NEAREST,
                                              .mipmapMode = VK_SAMPLER_MIPMAP_MODE_NEAREST},
                       NULL, &sampler));
    VkDescriptorSetLayout sl;
    CK(vkCreateDescriptorSetLayout(
        d,
        &(VkDescriptorSetLayoutCreateInfo){
            ST(DESCRIPTOR_SET_LAYOUT_CREATE_INFO), .bindingCount = 1,
            .pBindings = &(VkDescriptorSetLayoutBinding){0, VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1,
                                                         VK_SHADER_STAGE_FRAGMENT_BIT, NULL}},
        NULL, &sl));
    VkDescriptorPool pool;
    CK(vkCreateDescriptorPool(
        d,
        &(VkDescriptorPoolCreateInfo){
            ST(DESCRIPTOR_POOL_CREATE_INFO), .maxSets = 1, .poolSizeCount = 1,
            .pPoolSizes = &(VkDescriptorPoolSize){VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1}},
        NULL, &pool));
    VkDescriptorSet set;
    CK(vkAllocateDescriptorSets(d,
                                &(VkDescriptorSetAllocateInfo){ST(DESCRIPTOR_SET_ALLOCATE_INFO),
                                                               .descriptorPool = pool,
                                                               .descriptorSetCount = 1, .pSetLayouts = &sl},
                                &set));
    vkUpdateDescriptorSets(
        d, 1,
        &(VkWriteDescriptorSet){
            ST(WRITE_DESCRIPTOR_SET), .dstSet = set, .descriptorCount = 1,
            .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
            .pImageInfo =
                &(VkDescriptorImageInfo){sampler, texview, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL}},
        0, NULL);
    VkPipelineLayout pl;
    CK(vkCreatePipelineLayout(d,
                              &(VkPipelineLayoutCreateInfo){
                                  ST(PIPELINE_LAYOUT_CREATE_INFO),
                                  .setLayoutCount = 1,
                                  .pSetLayouts = &sl,
                              },
                              NULL, &pl));
    VkShaderModule vs = shader("vert.spv"), fs = shader("frag.spv");
    VkPipelineRenderingCreateInfo pri = {ST(PIPELINE_RENDERING_CREATE_INFO), .colorAttachmentCount = 1,
                                         .pColorAttachmentFormats = &fmt};
    VkRect2D area = {{0, 0}, {W, H}};
    VkPipeline pipeline;
    VkGraphicsPipelineCreateInfo gc = {
        ST(GRAPHICS_PIPELINE_CREATE_INFO),
        .pNext = &pri,
        .stageCount = 2,
        .pStages =
            (VkPipelineShaderStageCreateInfo[]){
                {ST(PIPELINE_SHADER_STAGE_CREATE_INFO), .stage = VK_SHADER_STAGE_VERTEX_BIT, .module = vs,
                 .pName = "main"},
                {ST(PIPELINE_SHADER_STAGE_CREATE_INFO), .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .module = fs,
                 .pName = "main"}},
        .pVertexInputState =
            &(VkPipelineVertexInputStateCreateInfo){ST(PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO)},
        .pInputAssemblyState =
            &(VkPipelineInputAssemblyStateCreateInfo){ST(PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO),
                                                      .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST},
        .pViewportState =
            &(VkPipelineViewportStateCreateInfo){
                ST(PIPELINE_VIEWPORT_STATE_CREATE_INFO), .viewportCount = 1,
                .pViewports = &(VkViewport){0, 0, W, H, 0, 1}, .scissorCount = 1, .pScissors = &area},
        .pRasterizationState =
            &(VkPipelineRasterizationStateCreateInfo){ST(PIPELINE_RASTERIZATION_STATE_CREATE_INFO),
                                                      .lineWidth = 1},
        .pMultisampleState =
            &(VkPipelineMultisampleStateCreateInfo){ST(PIPELINE_MULTISAMPLE_STATE_CREATE_INFO),
                                                    .rasterizationSamples = 1},
        .pColorBlendState =
            &(VkPipelineColorBlendStateCreateInfo){
                ST(PIPELINE_COLOR_BLEND_STATE_CREATE_INFO), .attachmentCount = 1,
                .pAttachments = &(VkPipelineColorBlendAttachmentState){.colorWriteMask = 15}},
        .layout = pl};
    if (hw)
        gc.flags = VK_PIPELINE_CREATE_CAPTURE_STATISTICS_BIT_KHR;
    CK(vkCreateGraphicsPipelines(d, 0, 1, &gc, NULL, &pipeline));
    if (hw)
        report(pipeline);
    VkCommandPool cp;
    CK(vkCreateCommandPool(d, &(VkCommandPoolCreateInfo){ST(COMMAND_POOL_CREATE_INFO)}, NULL, &cp));
    VkCommandBuffer cmd;
    CK(vkAllocateCommandBuffers(d,
                                &(VkCommandBufferAllocateInfo){ST(COMMAND_BUFFER_ALLOCATE_INFO),
                                                               .commandPool = cp, .commandBufferCount = 1},
                                &cmd));
    CK(vkBeginCommandBuffer(cmd, &(VkCommandBufferBeginInfo){ST(COMMAND_BUFFER_BEGIN_INFO)}));
    VkImageMemoryBarrier upload = {ST(IMAGE_MEMORY_BARRIER),
                                   .image = tex,
                                   .subresourceRange = sr,
                                   .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                   .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                                   .newLayout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                                   .dstAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT};
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, NULL,
                         0, NULL, 1, &upload);
    vkCmdCopyBufferToImage(cmd, buf, tex, upload.newLayout, 1,
                           &(VkBufferImageCopy){.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                                                .imageExtent = {128, 128, 1}});
    upload.oldLayout = upload.newLayout;
    upload.srcAccessMask = upload.dstAccessMask;
    upload.newLayout = VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL;
    upload.dstAccessMask = VK_ACCESS_SHADER_READ_BIT;
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, 0, 0,
                         NULL, 0, NULL, 1, &upload);
    VkQueryPool queries;
    CK(vkCreateQueryPool(d,
                         &(VkQueryPoolCreateInfo){ST(QUERY_POOL_CREATE_INFO),
                                                  .queryType = VK_QUERY_TYPE_TIMESTAMP, .queryCount = 2},
                         NULL, &queries));
    vkCmdResetQueryPool(cmd, queries, 0, 2);
    vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, queries, 0);
    VkImageMemoryBarrier b = {ST(IMAGE_MEMORY_BARRIER),
                              .image = img,
                              .subresourceRange = sr,
                              .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                              .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
                              .newLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
                              .dstAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT};
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                         VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, 0, 0, NULL, 0, NULL, 1, &b);
    VkRenderingAttachmentInfo ra = {ST(RENDERING_ATTACHMENT_INFO), .imageView = view,
                                    .imageLayout = b.newLayout, .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR,
                                    .storeOp = VK_ATTACHMENT_STORE_OP_STORE};
    vkCmdBeginRendering(cmd, &(VkRenderingInfo){ST(RENDERING_INFO), .layerCount = 1, .renderArea = area,
                                                .colorAttachmentCount = 1, .pColorAttachments = &ra});
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
    vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pl, 0, 1, &set, 0, NULL);
    vkCmdDraw(cmd, 3, 1, 0, 0);
    vkCmdEndRendering(cmd);
    vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, queries, 1);
    b.oldLayout = b.newLayout;
    b.srcAccessMask = b.dstAccessMask;
    b.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
    b.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, 1, &b);
    vkCmdCopyImageToBuffer(cmd, img, b.newLayout, buf, 1,
                           &(VkBufferImageCopy){.bufferOffset = OUTPUT * 4,
                                                .imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                                                .imageExtent = {W, H, 1}});
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1,
                         &(VkMemoryBarrier){ST(MEMORY_BARRIER),
                                            .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                                            .dstAccessMask = VK_ACCESS_HOST_READ_BIT},
                         0, NULL, 0, NULL);
    CK(vkEndCommandBuffer(cmd));
    unsigned fail = 0;
    for (unsigned j = 0; j < runs; j++) {
        CK(vkQueueSubmit(queue, 1,
                         &(VkSubmitInfo){ST(SUBMIT_INFO), .commandBufferCount = 1, .pCommandBuffers = &cmd},
                         0));
        CK(vkQueueWaitIdle(queue));
        uint64_t times[2];
        CK(vkGetQueryPoolResults(d, queries, 0, 2, sizeof times, times, 8,
                                 VK_QUERY_RESULT_WAIT_BIT | VK_QUERY_RESULT_64_BIT));
        if (times[1] <= times[0])
            return 7;
        printf("%.0f ", (times[1] - times[0]) * (double)props.limits.timestampPeriod);
    }
    if (runs) {
        for (unsigned y = 0; y < H; y++)
            for (unsigned x = 0; x < W; x++) {
                uint32_t sum[4] = {0};
                unsigned u = x, v = y;
                for (unsigned i = 0; i < taps; i++) {
                    uint32_t seed = i * 2654435769u + mode * 26699u;
                    unsigned off = ((seed ^ (seed >> 13)) * 0x85ebca6bu) >> 18;
                    if (i && i % (6 + mode % 7) == 0) {
                        u += sum[0] & 127;
                        v += sum[1] & 127;
                    }
                    unsigned addr = 4 * ((u + off) % 128 + 128 * ((v + (off >> 7)) % 128));
                    for (unsigned c = 0; c < 4; c++) {
                        uint32_t val = map[addr + c];
                        if (mode % 4 == 0)
                            val *= i * 2 + 11;
                        if (mode % 4 == 2)
                            val = map[addr + (c & 1)] ^ (i * 313);
                        if (mode % 4 == 3)
                            val ^= i * 361;
                        sum[c] += val;
                    }
                }
                for (unsigned c = 0; c < 4; c++)
                    if (sum[c] != map[OUTPUT + 4 * (y * W + x) + c])
                        fail++;
            }
        printf("\nchecked=%u failed=%u\n", W * H * 4, fail);
    }
    vkDestroyQueryPool(d, queries, NULL);
    vkDestroySampler(d, sampler, NULL);
    vkDestroyImageView(d, texview, NULL);
    vkDestroyImage(d, tex, NULL);
    vkFreeMemory(d, tm, NULL);
    vkDestroyCommandPool(d, cp, NULL);
    vkDestroyPipeline(d, pipeline, NULL);
    vkDestroyShaderModule(d, vs, NULL);
    vkDestroyShaderModule(d, fs, NULL);
    vkDestroyPipelineLayout(d, pl, NULL);
    vkDestroyDescriptorPool(d, pool, NULL);
    vkDestroyDescriptorSetLayout(d, sl, NULL);
    vkDestroyImageView(d, view, NULL);
    vkDestroyImage(d, img, NULL);
    vkFreeMemory(d, im, NULL);
    vkUnmapMemory(d, mem);
    vkDestroyBuffer(d, buf, NULL);
    vkFreeMemory(d, mem, NULL);
    vkDestroyDevice(d, NULL);
    vkDestroyInstance(instance, NULL);
    return !!fail;
}

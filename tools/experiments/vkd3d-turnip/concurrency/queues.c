#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <vulkan/vulkan.h>

#define CHECK(call)                                                                                          \
    do {                                                                                                     \
        VkResult rc_ = (call);                                                                               \
        if (rc_ != VK_SUCCESS) {                                                                             \
            fprintf(stderr, "%s failed: %d\n", #call, rc_);                                                  \
            exit(2);                                                                                         \
        }                                                                                                    \
    } while (0)
#define REQUIRE(condition)                                                                                   \
    do {                                                                                                     \
        if (!(condition)) {                                                                                  \
            fprintf(stderr, "failed: %s\n", #condition);                                                     \
            exit(3);                                                                                         \
        }                                                                                                    \
    } while (0)

enum { W = 1920, H = 1080, WORDS = W * H * 4, SIZE = WORDS * sizeof(uint32_t) };
static const VkFormat format = VK_FORMAT_R32G32B32A32_UINT;
static int stamps;
static VkDevice dev;
static VkPhysicalDeviceMemoryProperties mem;
static VkPipelineLayout layout;
static VkPipeline pipelines[2];
static VkImage image;
static VkImageView view;
static VkDeviceMemory image_memory;
static VkDescriptorSet set;

struct buffer {
    VkBuffer object;
    VkDeviceMemory memory;
    uint32_t *host;
};

struct lane {
    uint32_t family, index, bits;
    VkQueue queue;
    VkCommandPool pool;
    VkCommandBuffer cmd;
    VkQueryPool queries;
    VkFence fence;
};

static uint64_t boot_ns(void)
{
    struct timespec ts;
    REQUIRE(!clock_gettime(CLOCK_BOOTTIME, &ts));
    return ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

static uint32_t seed(uint32_t i)
{
    uint32_t v = i * 0x9e3779b9u + 0x8da6b343u;
    return v ^ (v >> 16);
}

static VkDeviceMemory allocate(VkMemoryRequirements r, VkMemoryPropertyFlags flags)
{
    unsigned i = 0;
    while (i < mem.memoryTypeCount &&
           (!(r.memoryTypeBits & (1u << i)) || (mem.memoryTypes[i].propertyFlags & flags) != flags))
        i++;
    REQUIRE(i < mem.memoryTypeCount);
    VkMemoryAllocateInfo info = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, .memoryTypeIndex = i, .allocationSize = r.size};
    VkDeviceMemory m;
    CHECK(vkAllocateMemory(dev, &info, NULL, &m));
    return m;
}

static struct buffer buffer(VkBufferUsageFlags usage)
{
    struct buffer b;
    VkBufferCreateInfo ci = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = SIZE, .usage = usage};
    CHECK(vkCreateBuffer(dev, &ci, NULL, &b.object));
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(dev, b.object, &req);
    b.memory = allocate(req, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    CHECK(vkBindBufferMemory(dev, b.object, b.memory, 0));
    void *p;
    CHECK(vkMapMemory(dev, b.memory, 0, SIZE, 0, &p));
    b.host = p;
    return b;
}

static void target(void)
{
    VkImageCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
                            .imageType = VK_IMAGE_TYPE_2D,
                            .format = format,
                            .extent = {W, H, 1},
                            .mipLevels = 1,
                            .arrayLayers = 1,
                            .samples = VK_SAMPLE_COUNT_1_BIT,
                            .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT};
    CHECK(vkCreateImage(dev, &ic, NULL, &image));
    VkMemoryRequirements req;
    vkGetImageMemoryRequirements(dev, image, &req);
    image_memory = allocate(req, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
    CHECK(vkBindImageMemory(dev, image, image_memory, 0));
    VkImageViewCreateInfo vc = {.sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
                                .viewType = VK_IMAGE_VIEW_TYPE_2D,
                                .format = format,
                                .image = image,
                                .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    CHECK(vkCreateImageView(dev, &vc, NULL, &view));
}

static VkPipelineShaderStageCreateInfo shader(const char *dir, const char *stage, VkShaderStageFlagBits flag)
{
    char name[1024];
    int n = snprintf(name, sizeof(name), "%s/%s.spv", dir, stage);
    REQUIRE(n > 0 && (size_t)n < sizeof(name));
    FILE *f = fopen(name, "rb");
    REQUIRE(f && !fseek(f, 0, SEEK_END));
    long len = ftell(f);
    REQUIRE(len > 0 && len % 4 == 0 && len <= 65536);
    rewind(f);
    uint32_t *code = malloc(len);
    REQUIRE(code && fread(code, len, 1, f) == 1);
    fclose(f);
    VkShaderModuleCreateInfo ci = {
        .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, .pCode = code, .codeSize = len};
    VkShaderModule mod;
    CHECK(vkCreateShaderModule(dev, &ci, NULL, &mod));
    free(code);
    return (VkPipelineShaderStageCreateInfo){.sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
                                             .stage = flag,
                                             .pName = "main",
                                             .module = mod};
}

static void build(const char *dir)
{
    VkPipelineShaderStageCreateInfo stages[] = {shader(dir, "vert", VK_SHADER_STAGE_VERTEX_BIT),
                                                shader(dir, "frag", VK_SHADER_STAGE_FRAGMENT_BIT),
                                                shader(dir, "comp", VK_SHADER_STAGE_COMPUTE_BIT)};
    VkPipelineRenderingCreateInfo rendering = {.sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO,
                                               .colorAttachmentCount = 1,
                                               .pColorAttachmentFormats = &format};
    VkPipelineVertexInputStateCreateInfo vi = {.sType =
                                                   VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    VkPipelineInputAssemblyStateCreateInfo ia = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
        .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST};
    VkViewport vp = {0, 0, W, H, 0, 1};
    VkRect2D rect = {{0, 0}, {W, H}};
    VkPipelineViewportStateCreateInfo vs = {.sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO,
                                            .viewportCount = 1,
                                            .pViewports = &vp,
                                            .scissorCount = 1,
                                            .pScissors = &rect};
    VkPipelineRasterizationStateCreateInfo rs = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1};
    VkPipelineMultisampleStateCreateInfo ms = {.sType =
                                                   VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
                                               .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT};
    VkPipelineColorBlendAttachmentState color = {.colorWriteMask = 15};
    VkPipelineColorBlendStateCreateInfo cb = {.sType =
                                                  VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO,
                                              .attachmentCount = 1,
                                              .pAttachments = &color};
    VkGraphicsPipelineCreateInfo gfx = {.sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
                                        .pNext = &rendering,
                                        .layout = layout,
                                        .stageCount = 2,
                                        .pStages = stages,
                                        .pVertexInputState = &vi,
                                        .pInputAssemblyState = &ia,
                                        .pViewportState = &vs,
                                        .pRasterizationState = &rs,
                                        .pMultisampleState = &ms,
                                        .pColorBlendState = &cb};
    CHECK(vkCreateGraphicsPipelines(dev, VK_NULL_HANDLE, 1, &gfx, NULL, &pipelines[0]));
    VkComputePipelineCreateInfo cs = {
        .sType = VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO, .layout = layout, .stage = stages[2]};
    CHECK(vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &cs, NULL, &pipelines[1]));
    for (int i = 0; i < 3; i++)
        vkDestroyShaderModule(dev, stages[i].module, NULL);
}

static void transition(VkCommandBuffer cmd, int readback)
{
    VkImageMemoryBarrier barrier = {
        .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
        .image = image,
        .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
        .srcAccessMask = readback ? VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT : 0,
        .dstAccessMask = readback ? VK_ACCESS_TRANSFER_READ_BIT : VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT,
        .oldLayout = readback ? VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL : VK_IMAGE_LAYOUT_UNDEFINED,
        .newLayout =
            readback ? VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL : VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
        .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1}};
    vkCmdPipelineBarrier(
        cmd, readback ? VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT : VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
        readback ? VK_PIPELINE_STAGE_TRANSFER_BIT : VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, 0, 0, NULL,
        0, NULL, 1, &barrier);
}

static void draw(VkCommandBuffer cmd)
{
    transition(cmd, 0);
    VkRenderingAttachmentInfo att = {.sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO,
                                     .imageView = view,
                                     .imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
                                     .loadOp = VK_ATTACHMENT_LOAD_OP_DONT_CARE,
                                     .storeOp = VK_ATTACHMENT_STORE_OP_STORE};
    VkRenderingInfo info = {.sType = VK_STRUCTURE_TYPE_RENDERING_INFO,
                            .renderArea = {{0, 0}, {W, H}},
                            .layerCount = 1,
                            .colorAttachmentCount = 1,
                            .pColorAttachments = &att};
    vkCmdBeginRendering(cmd, &info);
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, pipelines[0]);
    vkCmdDraw(cmd, 3, 1, 0, 0);
    vkCmdEndRendering(cmd);
}

static void dispatch(VkCommandBuffer cmd)
{
    vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pipelines[1]);
    vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, NULL);
    for (unsigned i = 0; i < 5; i++) {
        vkCmdDispatch(cmd, W / 8, H / 8, 1);
        VkMemoryBarrier mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                              .srcAccessMask = VK_ACCESS_SHADER_WRITE_BIT,
                              .dstAccessMask = VK_ACCESS_SHADER_READ_BIT | VK_ACCESS_SHADER_WRITE_BIT |
                                               VK_ACCESS_HOST_READ_BIT};
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT,
                             VK_PIPELINE_STAGE_COMPUTE_SHADER_BIT | VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &mb, 0,
                             NULL, 0, NULL);
    }
}

static void record(struct lane *l, unsigned k, int serial)
{
    vkGetDeviceQueue(dev, l->family, l->index, &l->queue);
    VkCommandPoolCreateInfo pc = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
                                  .queueFamilyIndex = l->family};
    CHECK(vkCreateCommandPool(dev, &pc, NULL, &l->pool));
    VkCommandBufferAllocateInfo ca = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
                                      .commandPool = l->pool,
                                      .commandBufferCount = 1};
    CHECK(vkAllocateCommandBuffers(dev, &ca, &l->cmd));
    VkQueryPoolCreateInfo qc = {.sType = VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO,
                                .queryType = VK_QUERY_TYPE_TIMESTAMP,
                                .queryCount = 2};
    if (stamps)
        CHECK(vkCreateQueryPool(dev, &qc, NULL, &l->queries));
    VkFenceCreateInfo fc = {.sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    CHECK(vkCreateFence(dev, &fc, NULL, &l->fence));
    VkCommandBufferBeginInfo bc = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(vkBeginCommandBuffer(l->cmd, &bc));
    if (stamps)
        vkCmdResetQueryPool(l->cmd, l->queries, 0, 2);
    if (k && serial)
        vkCmdPipelineBarrier(l->cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
                             0, 0, NULL, 0, NULL, 0, NULL);
    if (stamps)
        vkCmdWriteTimestamp(l->cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, l->queries, 0);
    if (k)
        dispatch(l->cmd);
    else
        draw(l->cmd);
    if (stamps)
        vkCmdWriteTimestamp(l->cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, l->queries, 1);
    CHECK(vkEndCommandBuffer(l->cmd));
}

static void submit(struct lane *l)
{
    VkSubmitInfo sub = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &l->cmd};
    CHECK(vkQueueSubmit(l->queue, 1, &sub, l->fence));
}

static void read_image(struct lane *l, VkBuffer dst)
{
    CHECK(vkResetFences(dev, 1, &l->fence));
    CHECK(vkResetCommandPool(dev, l->pool, 0));
    VkCommandBufferBeginInfo bc = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(vkBeginCommandBuffer(l->cmd, &bc));
    transition(l->cmd, 1);
    VkBufferImageCopy region = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
                                .imageExtent = {W, H, 1}};
    vkCmdCopyImageToBuffer(l->cmd, image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, dst, 1, &region);
    VkMemoryBarrier mb = {.sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
                          .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                          .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
    vkCmdPipelineBarrier(l->cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1, &mb, 0,
                         NULL, 0, NULL);
    CHECK(vkEndCommandBuffer(l->cmd));
    submit(l);
    CHECK(vkWaitForFences(dev, 1, &l->fence, VK_TRUE, 5000000000ull));
}

int main(int argc, char **argv)
{
    REQUIRE(argc == 5);
    stamps = !strcmp(argv[4], "both");
    REQUIRE(stamps || !strcmp(argv[4], "host"));
    int software = !strcmp(argv[2], "software");
    REQUIRE(software || !strcmp(argv[2], "device"));
    int serial = !strcmp(argv[3], "serial"), peer = !strcmp(argv[3], "peer"),
        dedicated = !strcmp(argv[3], "dedicated");
    REQUIRE(serial || peer || dedicated || !strcmp(argv[3], "free"));
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .apiVersion = VK_API_VERSION_1_3,
                             .pApplicationName = "Queue overlap"};
    VkInstanceCreateInfo ic = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&ic, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t n = 1;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    REQUIRE(n == 1);
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    REQUIRE(props.apiVersion >= VK_API_VERSION_1_3 &&
            (!stamps || (props.limits.timestampComputeAndGraphics && props.limits.timestampPeriod > 0)));
    REQUIRE(software ? props.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU
                     : props.deviceType != VK_PHYSICAL_DEVICE_TYPE_CPU);
    vkGetPhysicalDeviceMemoryProperties(gpu, &mem);
    VkPhysicalDeviceDynamicRenderingFeatures dr = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES};
    VkPhysicalDeviceFeatures2 features = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2,
                                          .pNext = &dr};
    vkGetPhysicalDeviceFeatures2(gpu, &features);
    REQUIRE(dr.dynamicRendering);
    VkQueueFamilyProperties q[32];
    n = 32;
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &n, q);
    uint32_t graphics = n, async = n;
    for (unsigned i = 0; i < n; i++) {
        if (!(q[i].queueFlags & VK_QUEUE_COMPUTE_BIT) || (stamps && !q[i].timestampValidBits))
            continue;
        if (q[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
            if (graphics == n && q[i].queueCount >= (peer ? 2u : 1u))
                graphics = i;
        } else if (async == n)
            async = i;
    }
    REQUIRE(graphics < n && (!dedicated || async < n));
    struct lane l[2] = {{.family = graphics}, {.family = dedicated ? async : graphics, .index = peer}};
    for (unsigned k = 0; k < 2; k++)
        l[k].bits = q[l[k].family].timestampValidBits;
    printf("gpu=%s vendor=%x id=%x mode=%s queues=%u:%u,%u:%u bits=%u,%u period=%.9g clocks=%s\n",
           props.deviceName, props.vendorID, props.deviceID, argv[3], graphics, 0u, l[1].family, l[1].index,
           l[0].bits, l[1].bits, props.limits.timestampPeriod, argv[4]);
    float priorities[] = {.5f, .5f};
    VkDeviceQueueCreateInfo qi[2];
    for (int k = 0; k < 2; k++)
        qi[k] = (VkDeviceQueueCreateInfo){.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
                                          .queueFamilyIndex = l[k].family,
                                          .queueCount = peer ? 2u : 1u,
                                          .pQueuePriorities = priorities};
    VkDeviceCreateInfo dc = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
                             .pNext = &dr,
                             .pQueueCreateInfos = qi,
                             .queueCreateInfoCount = dedicated ? 2u : 1u};
    CHECK(vkCreateDevice(gpu, &dc, NULL, &dev));
    VkDescriptorSetLayoutBinding binding = {.descriptorType = VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
                                            .descriptorCount = 1,
                                            .stageFlags = VK_SHADER_STAGE_COMPUTE_BIT};
    VkDescriptorSetLayoutCreateInfo sc = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO,
                                          .bindingCount = 1,
                                          .pBindings = &binding};
    VkDescriptorSetLayout sl;
    CHECK(vkCreateDescriptorSetLayout(dev, &sc, NULL, &sl));
    VkPipelineLayoutCreateInfo pc = {
        .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, .setLayoutCount = 1, .pSetLayouts = &sl};
    CHECK(vkCreatePipelineLayout(dev, &pc, NULL, &layout));
    target();
    build(argv[1]);
    struct buffer b[2] = {buffer(VK_BUFFER_USAGE_TRANSFER_DST_BIT),
                          buffer(VK_BUFFER_USAGE_STORAGE_BUFFER_BIT)};
    for (unsigned i = 0; i < WORDS; i++)
        b[1].host[i] = seed(i);
    VkDescriptorPoolSize count = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1};
    VkDescriptorPoolCreateInfo poolinfo = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
                                           .maxSets = 1,
                                           .poolSizeCount = 1,
                                           .pPoolSizes = &count};
    VkDescriptorPool pool;
    CHECK(vkCreateDescriptorPool(dev, &poolinfo, NULL, &pool));
    VkDescriptorSetAllocateInfo alloc = {.sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
                                         .descriptorPool = pool,
                                         .descriptorSetCount = 1,
                                         .pSetLayouts = &sl};
    CHECK(vkAllocateDescriptorSets(dev, &alloc, &set));
    VkDescriptorBufferInfo buf = {b[1].object, 0, SIZE};
    VkWriteDescriptorSet wr = {.sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
                               .dstSet = set,
                               .descriptorType = count.type,
                               .descriptorCount = 1,
                               .pBufferInfo = &buf};
    vkUpdateDescriptorSets(dev, 1, &wr, 0, NULL);
    for (unsigned k = 0; k < 2; k++)
        record(&l[k], k, serial);
    unsigned passes = software ? 3 : 191;
    VkFence fences[] = {l[0].fence, l[1].fence};
    for (unsigned pass = 0; pass < passes; pass++) {
        CHECK(vkResetFences(dev, 2, fences));
        uint64_t start = boot_ns();
        submit(&l[0]);
        uint64_t middle = boot_ns();
        submit(&l[1]);
        CHECK(vkWaitForFences(dev, 2, fences, VK_TRUE, 10000000000ull));
        uint64_t end = boot_ns();
        if (!stamps) {
            printf("%u %" PRIu64 " %" PRIu64 " %" PRIu64 "\n", pass, start, middle, end);
            continue;
        }
        uint64_t ticks[2][2];
        for (unsigned k = 0; k < 2; k++)
            CHECK(vkGetQueryPoolResults(dev, l[k].queries, 0, 2, sizeof(ticks[k]), ticks[k], sizeof(uint64_t),
                                        VK_QUERY_RESULT_64_BIT));
        printf("%u %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 "\n",
               pass, start, middle, end, ticks[0][0], ticks[0][1], ticks[1][0], ticks[1][1]);
    }
    read_image(&l[0], b[0].object);
    unsigned errors[2] = {0};
    for (unsigned i = 0; i < WORDS; i++) {
        uint32_t x = seed(i);
        errors[0] += b[0].host[i] != ((x & 65535u) + ((x & 1u) ? 36 : 4) * 128);
        errors[1] += b[1].host[i] != (x ^ 0x12345678u);
    }
    printf("checked=%u errors=%u,%u\n", WORDS * 2, errors[0], errors[1]);
    CHECK(vkDeviceWaitIdle(dev));
    for (unsigned k = 0; k < 2; k++) {
        vkDestroyFence(dev, l[k].fence, NULL);
        vkDestroyCommandPool(dev, l[k].pool, NULL);
        vkDestroyQueryPool(dev, l[k].queries, NULL);
        vkDestroyPipeline(dev, pipelines[k], NULL);
        vkUnmapMemory(dev, b[k].memory);
        vkDestroyBuffer(dev, b[k].object, NULL);
        vkFreeMemory(dev, b[k].memory, NULL);
    }
    vkDestroyDescriptorPool(dev, pool, NULL);
    vkDestroyPipelineLayout(dev, layout, NULL);
    vkDestroyDescriptorSetLayout(dev, sl, NULL);
    vkDestroyImageView(dev, view, NULL);
    vkDestroyImage(dev, image, NULL);
    vkFreeMemory(dev, image_memory, NULL);
    vkDestroyDevice(dev, NULL);
    vkDestroyInstance(instance, NULL);
    return errors[0] || errors[1];
}

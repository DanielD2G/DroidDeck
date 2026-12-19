#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include <vulkan/vulkan.h>

#ifdef DD_INSPECT
extern void inspect_resolves(VkCommandBuffer handle);
#endif

#define ST(type) .sType = VK_STRUCTURE_TYPE_##type
#define CHECK(call)                                                            \
    do {                                                                       \
        VkResult result = (call);                                              \
        if (result != VK_SUCCESS) {                                            \
            fprintf(stderr, "line %d: %s returned %d\n", __LINE__, #call, result); \
            goto cleanup;                                                      \
        }                                                                      \
    } while (0)

enum { PASSES = 4, MAX_COLORS = 5, SIZE = 128 };

static const struct mode {
    const char *name;
    unsigned colors;
    bool resolve;
} modes[] = {
    {"depth0", 0, false}, {"color1", 1, false}, {"color5", 5, false},
    {"msaa", 1, true},    {"hole", 2, true},    {"depth", 0, true},
};

struct target {
    VkImage image;
    VkDeviceMemory memory;
    VkImageView view[PASSES];
};

#ifndef DD_INSPECT
enum { PIXELS = SIZE * SIZE, IMAGE_BYTES = PASSES * PIXELS * 4 };

static void expected_pixel(bool depth, unsigned p, unsigned slot, unsigned char pixel[4])
{
    if (depth) {
        const float z = (p + 1) * 0.125f;
        memcpy(pixel, &z, sizeof z);
    } else {
        pixel[0] = 23 + 47 * p;
        pixel[1] = 31 + 37 * slot;
        pixel[2] = 53 + 7 * (p * MAX_COLORS + slot);
        pixel[3] = 255;
    }
}

static unsigned check_pixels(const unsigned char *data, const struct mode *mode, unsigned outputs)
{
    unsigned failed = 0;
    for (unsigned i = 0; i < outputs; i++) {
        const unsigned slot = mode->resolve && mode->colors ? mode->colors - 1 : i;
        for (unsigned p = 0; p < PASSES; p++) {
            unsigned char expected[4];
            expected_pixel(!mode->colors, p, slot, expected);
            for (unsigned j = 0; j < PIXELS; j++, data += 4) {
                if (!memcmp(data, expected, 4))
                    continue;
                if (++failed <= 4)
                    fprintf(stderr, "slot=%u layer=%u x=%u y=%u got=%02x%02x%02x%02x "
                                    "expected=%02x%02x%02x%02x\n",
                            slot, p, j % SIZE, j / SIZE, data[0], data[1], data[2], data[3],
                            expected[0], expected[1], expected[2], expected[3]);
            }
        }
    }
    printf("checked=%u failed=%u\n", outputs * PASSES * PIXELS, failed);
    return failed;
}
#endif

int main(int argc, char **argv)
{
    const struct mode *mode = NULL;
    for (unsigned i = 0; argc == 2 && i < sizeof modes / sizeof modes[0]; i++)
        if (!strcmp(argv[1], modes[i].name))
            mode = &modes[i];
    if (!mode) {
        fprintf(stderr, "usage: %s depth0|color1|color5|msaa|hole|depth\n", argv[0]);
        return 2;
    }

    const bool depth = !mode->colors;
    const unsigned count = mode->resolve ? 2 : depth ? 1 : mode->colors;
    const VkFormat format = depth ? VK_FORMAT_D32_SFLOAT : VK_FORMAT_R8G8B8A8_UNORM;
    const VkImageLayout layout = depth ? VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL
                                       : VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
    const VkImageAspectFlags aspect = depth ? VK_IMAGE_ASPECT_DEPTH_BIT : VK_IMAGE_ASPECT_COLOR_BIT;
    struct target targets[MAX_COLORS] = {0};
    VkImageMemoryBarrier barriers[MAX_COLORS];
    VkInstance instance = VK_NULL_HANDLE;
    VkDevice device = VK_NULL_HANDLE;
    VkCommandPool pool = VK_NULL_HANDLE;
    int status = 1;
#ifndef DD_INSPECT
    const unsigned first = mode->resolve ? 1 : 0;
    const unsigned outputs = count - first;
    VkBuffer buffer = VK_NULL_HANDLE;
    VkDeviceMemory host = VK_NULL_HANDLE;
    void *mapped = NULL;
#endif

    VkApplicationInfo app = {ST(APPLICATION_INFO), .apiVersion = VK_API_VERSION_1_3};
    VkInstanceCreateInfo ic = {ST(INSTANCE_CREATE_INFO), .pApplicationInfo = &app};
    CHECK(vkCreateInstance(&ic, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t n = 1;
    CHECK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    if (!n) {
        fprintf(stderr, "no Vulkan device\n");
        goto cleanup;
    }
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu, &props);
    printf("device=%s vendor=%x id=%x mode=%s passes=%d\n",
           props.deviceName, props.vendorID, props.deviceID, mode->name, PASSES);
    if (props.apiVersion < VK_API_VERSION_1_3 || props.limits.maxColorAttachments < mode->colors) {
        fprintf(stderr, "requires Vulkan 1.3 and %u color attachments\n", mode->colors);
        goto cleanup;
    }
    VkQueueFamilyProperties families[16];
    n = sizeof families / sizeof families[0];
    vkGetPhysicalDeviceQueueFamilyProperties(gpu, &n, families);
    uint32_t family = 0;
    while (family < n && !(families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT))
        family++;
    if (family == n) {
        fprintf(stderr, "no graphics queue\n");
        goto cleanup;
    }
    float priority = 1;
    VkDeviceQueueCreateInfo qi = {ST(DEVICE_QUEUE_CREATE_INFO), .queueFamilyIndex = family,
                                  .queueCount = 1, .pQueuePriorities = &priority};
    VkPhysicalDeviceDynamicRenderingFeatures dr = {
        ST(PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES), .dynamicRendering = VK_TRUE};
    VkDeviceCreateInfo dc = {ST(DEVICE_CREATE_INFO), .pNext = &dr,
                             .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi};
    CHECK(vkCreateDevice(gpu, &dc, NULL, &device));
    VkQueue queue;
    vkGetDeviceQueue(device, family, 0, &queue);
    VkPhysicalDeviceMemoryProperties memory;
    vkGetPhysicalDeviceMemoryProperties(gpu, &memory);

    /* Separate layers keep the four passes independent after one layout transition. */
    for (unsigned i = 0; i < count; i++) {
        struct target *t = &targets[i];
        VkImageCreateInfo image = {
            ST(IMAGE_CREATE_INFO), .imageType = VK_IMAGE_TYPE_2D, .format = format,
            .extent = {SIZE, SIZE, 1}, .mipLevels = 1, .arrayLayers = PASSES,
            .samples = mode->resolve && i == 0 ? VK_SAMPLE_COUNT_4_BIT : VK_SAMPLE_COUNT_1_BIT,
            .usage = depth ? VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT : VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT};
#ifndef DD_INSPECT
        if (i >= first)
            image.usage |= VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
#endif
        CHECK(vkCreateImage(device, &image, NULL, &t->image));
        VkMemoryRequirements req;
        vkGetImageMemoryRequirements(device, t->image, &req);
        uint32_t type = 0;
        while (type < memory.memoryTypeCount && !(req.memoryTypeBits & (1u << type)))
            type++;
        if (type == memory.memoryTypeCount) {
            fprintf(stderr, "no memory type for image %u\n", i);
            goto cleanup;
        }
        VkMemoryAllocateInfo alloc = {ST(MEMORY_ALLOCATE_INFO), .allocationSize = req.size,
                                      .memoryTypeIndex = type};
        CHECK(vkAllocateMemory(device, &alloc, NULL, &t->memory));
        CHECK(vkBindImageMemory(device, t->image, t->memory, 0));
        for (unsigned p = 0; p < PASSES; p++) {
            VkImageViewCreateInfo view = {
                ST(IMAGE_VIEW_CREATE_INFO), .image = t->image, .viewType = VK_IMAGE_VIEW_TYPE_2D,
                .format = format, .subresourceRange = {aspect, 0, 1, p, 1}};
            CHECK(vkCreateImageView(device, &view, NULL, &t->view[p]));
        }
        barriers[i] = (VkImageMemoryBarrier){
            ST(IMAGE_MEMORY_BARRIER), .image = t->image, .subresourceRange = {aspect, 0, 1, 0, PASSES},
            .oldLayout = VK_IMAGE_LAYOUT_UNDEFINED, .newLayout = layout,
            .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED, .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
            .dstAccessMask = depth ? VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT
                                   : VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT};
    }

#ifndef DD_INSPECT
    if (mode->resolve)
        barriers[first].dstAccessMask |= VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
    VkBufferCreateInfo bc = {ST(BUFFER_CREATE_INFO), .size = outputs * IMAGE_BYTES,
                             .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT};
    CHECK(vkCreateBuffer(device, &bc, NULL, &buffer));
    VkMemoryRequirements buffer_req;
    vkGetBufferMemoryRequirements(device, buffer, &buffer_req);
    uint32_t visible = 0;
    while (visible < memory.memoryTypeCount &&
           (!(buffer_req.memoryTypeBits & (1u << visible)) ||
            !(memory.memoryTypes[visible].propertyFlags & VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT)))
        visible++;
    if (visible == memory.memoryTypeCount) {
        fprintf(stderr, "no host-visible memory for readback\n");
        goto cleanup;
    }
    VkMemoryAllocateInfo host_alloc = {ST(MEMORY_ALLOCATE_INFO), .allocationSize = buffer_req.size,
                                       .memoryTypeIndex = visible};
    CHECK(vkAllocateMemory(device, &host_alloc, NULL, &host));
    CHECK(vkBindBufferMemory(device, buffer, host, 0));
#endif

    VkCommandPoolCreateInfo pc = {ST(COMMAND_POOL_CREATE_INFO), .queueFamilyIndex = family};
    CHECK(vkCreateCommandPool(device, &pc, NULL, &pool));
    VkCommandBufferAllocateInfo ca = {ST(COMMAND_BUFFER_ALLOCATE_INFO), .commandPool = pool,
                                      .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY, .commandBufferCount = 1};
    VkCommandBuffer cmd;
    CHECK(vkAllocateCommandBuffers(device, &ca, &cmd));
    VkCommandBufferBeginInfo begin = {ST(COMMAND_BUFFER_BEGIN_INFO)};
    CHECK(vkBeginCommandBuffer(cmd, &begin));
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, VK_PIPELINE_STAGE_ALL_GRAPHICS_BIT,
                         0, 0, NULL, 0, NULL, count, barriers);
    for (unsigned p = 0; p < PASSES; p++) {
        VkRenderingAttachmentInfo attachments[MAX_COLORS];
        for (unsigned i = 0; i < (depth ? 1 : mode->colors); i++) {
            VkRenderingAttachmentInfo *a = &attachments[i];
            *a = (VkRenderingAttachmentInfo){
                ST(RENDERING_ATTACHMENT_INFO), .imageLayout = layout,
                .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE,
                .clearValue.color.float32 = {0.5f, 0, 0, 1}};
            if (depth)
                a->clearValue.depthStencil = (VkClearDepthStencilValue){0.5f, 0};
#ifndef DD_INSPECT
            unsigned char signal[4];
            expected_pixel(depth, p, i, signal);
            if (depth)
                memcpy(&a->clearValue.depthStencil.depth, signal, sizeof signal);
            else
                for (unsigned c = 0; c < 4; c++)
                    a->clearValue.color.float32[c] = signal[c] / 255.0f;
#endif
            if (!mode->resolve) {
                a->imageView = targets[i].view[p];
            } else if (depth || i + 1 == mode->colors) {
                a->imageView = targets[0].view[p];
                a->resolveMode = depth ? VK_RESOLVE_MODE_SAMPLE_ZERO_BIT : VK_RESOLVE_MODE_AVERAGE_BIT;
                a->resolveImageView = targets[1].view[p];
                a->resolveImageLayout = layout;
            }
        }
        VkRenderingInfo render = {ST(RENDERING_INFO), .renderArea.extent = {SIZE, SIZE}, .layerCount = 1,
                                  .colorAttachmentCount = mode->colors,
                                  .pColorAttachments = depth ? NULL : attachments,
                                  .pDepthAttachment = depth ? attachments : NULL};
        vkCmdBeginRendering(cmd, &render);
        vkCmdEndRendering(cmd);
    }
#ifndef DD_INSPECT
    for (unsigned i = first; i < count; i++) {
        barriers[i].oldLayout = layout;
        barriers[i].newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
        barriers[i].srcAccessMask = barriers[i].dstAccessMask;
        barriers[i].dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
    }
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_GRAPHICS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         0, 0, NULL, 0, NULL, outputs, barriers + first);
    for (unsigned i = first; i < count; i++) {
        VkBufferImageCopy region = {.bufferOffset = (i - first) * IMAGE_BYTES,
                                    .imageSubresource = {aspect, 0, 0, PASSES},
                                    .imageExtent = {SIZE, SIZE, 1}};
        vkCmdCopyImageToBuffer(cmd, targets[i].image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                               buffer, 1, &region);
    }
    VkMemoryBarrier readback = {ST(MEMORY_BARRIER), .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
                                .dstAccessMask = VK_ACCESS_HOST_READ_BIT};
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT,
                         0, 1, &readback, 0, NULL, 0, NULL);
#endif
    CHECK(vkEndCommandBuffer(cmd));
#ifdef DD_INSPECT
    inspect_resolves(cmd);
#endif
    VkSubmitInfo submit = {ST(SUBMIT_INFO), .commandBufferCount = 1, .pCommandBuffers = &cmd};
    CHECK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
    CHECK(vkQueueWaitIdle(queue));
#ifndef DD_INSPECT
    CHECK(vkMapMemory(device, host, 0, VK_WHOLE_SIZE, 0, &mapped));
    VkMappedMemoryRange range = {ST(MAPPED_MEMORY_RANGE), .memory = host, .size = VK_WHOLE_SIZE};
    CHECK(vkInvalidateMappedMemoryRanges(device, 1, &range));
    if (check_pixels(mapped, mode, outputs))
        goto cleanup;
#endif
    status = 0;

cleanup:
    if (device) {
        vkDestroyCommandPool(device, pool, NULL);
#ifndef DD_INSPECT
        if (mapped)
            vkUnmapMemory(device, host);
        vkDestroyBuffer(device, buffer, NULL);
        vkFreeMemory(device, host, NULL);
#endif
        for (unsigned i = 0; i < count; i++) {
            for (unsigned p = 0; p < PASSES; p++)
                vkDestroyImageView(device, targets[i].view[p], NULL);
            vkDestroyImage(device, targets[i].image, NULL);
            vkFreeMemory(device, targets[i].memory, NULL);
        }
        vkDestroyDevice(device, NULL);
    }
    if (instance)
        vkDestroyInstance(instance, NULL);
    return status;
}

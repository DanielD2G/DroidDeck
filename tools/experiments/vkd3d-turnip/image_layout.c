#include <inttypes.h>
#include <stdio.h>
#include <vulkan/vulkan.h>

#define CHECK(call) do { VkResult result = (call); if (result != VK_SUCCESS) { \
    fprintf(stderr, "%s failed (%d)\n", #call, result); return 1; } } while (0)

int main(void)
{
    VkApplicationInfo app = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO, .apiVersion = VK_API_VERSION_1_2};
    VkInstanceCreateInfo instance_info = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app};
    VkInstance instance;
    CHECK(vkCreateInstance(&instance_info, NULL, &instance));
    VkPhysicalDevice gpu;
    uint32_t count = 1;
    CHECK(vkEnumeratePhysicalDevices(instance, &count, &gpu));
    if (!count)
        return 2;

    VkPhysicalDeviceZeroInitializeDeviceMemoryFeaturesEXT zero = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ZERO_INITIALIZE_DEVICE_MEMORY_FEATURES_EXT};
    VkPhysicalDeviceImageCompressionControlFeaturesEXT control = {
        .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_COMPRESSION_CONTROL_FEATURES_EXT, .pNext = &zero};
    VkPhysicalDeviceFeatures2 features = {.sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, .pNext = &control};
    vkGetPhysicalDeviceFeatures2(gpu, &features);
    if (!zero.zeroInitializeDeviceMemory || !control.imageCompressionControl)
        return 3;
    float priority = 1.0f;
    VkDeviceQueueCreateInfo queue = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueCount = 1, .pQueuePriorities = &priority};
    const char *extensions[] = {VK_EXT_IMAGE_COMPRESSION_CONTROL_EXTENSION_NAME,
                                VK_EXT_ZERO_INITIALIZE_DEVICE_MEMORY_EXTENSION_NAME};
    VkDeviceCreateInfo device_info = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &control,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &queue, .enabledExtensionCount = 2,
        .ppEnabledExtensionNames = extensions};
    VkDevice device;
    CHECK(vkCreateDevice(gpu, &device_info, NULL, &device));
    PFN_vkGetImageSubresourceLayout2EXT layout = (PFN_vkGetImageSubresourceLayout2EXT)
        vkGetDeviceProcAddr(device, "vkGetImageSubresourceLayout2EXT");
    if (!layout)
        return 4;

    const VkFormat formats[] = {VK_FORMAT_R8_UNORM, VK_FORMAT_R8G8_UNORM, VK_FORMAT_R16_SFLOAT,
        VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R16G16_SFLOAT, VK_FORMAT_R32_SFLOAT,
        VK_FORMAT_R16G16B16A16_SFLOAT, VK_FORMAT_R32G32B32A32_SFLOAT};
    puts("format,storage,allow,ubwc,bytes");
    for (unsigned i = 0; i < sizeof(formats) / sizeof(formats[0]); ++i)
    for (unsigned storage = 0; storage < 2; ++storage)
    for (unsigned allow = 0; allow < 2; ++allow)
    {
        VkImageCompressionControlEXT compression = {.sType = VK_STRUCTURE_TYPE_IMAGE_COMPRESSION_CONTROL_EXT,
            .flags = VK_IMAGE_COMPRESSION_DISABLED_EXT};
        VkImageCreateInfo info = {.sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
            .pNext = allow ? NULL : &compression, .imageType = VK_IMAGE_TYPE_2D,
            .flags = allow ? 0 : VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT,
            .format = formats[i], .extent = {1920, 1080, 1}, .mipLevels = 1, .arrayLayers = 1,
            .tiling = VK_IMAGE_TILING_OPTIMAL, .samples = VK_SAMPLE_COUNT_1_BIT,
            .usage = VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT |
                VK_IMAGE_USAGE_TRANSFER_DST_BIT | (storage ? VK_IMAGE_USAGE_STORAGE_BIT : 0),
            .initialLayout = VK_IMAGE_LAYOUT_ZERO_INITIALIZED_EXT};
        VkImageFormatProperties supported;
        if (vkGetPhysicalDeviceImageFormatProperties(gpu, formats[i], info.imageType, info.tiling,
                info.usage, info.flags, &supported) != VK_SUCCESS)
            return 5;
        VkImage image;
        CHECK(vkCreateImage(device, &info, NULL, &image));
        VkImageSubresource2EXT sub = {.sType = VK_STRUCTURE_TYPE_IMAGE_SUBRESOURCE_2_EXT,
            .imageSubresource = {.aspectMask = VK_IMAGE_ASPECT_COLOR_BIT}};
        VkImageCompressionPropertiesEXT props = {.sType = VK_STRUCTURE_TYPE_IMAGE_COMPRESSION_PROPERTIES_EXT,
            .imageCompressionFlags = VK_IMAGE_COMPRESSION_FLAG_BITS_MAX_ENUM_EXT};
        VkSubresourceLayout2EXT out = {.sType = VK_STRUCTURE_TYPE_SUBRESOURCE_LAYOUT_2_EXT, .pNext = &props};
        layout(device, image, &sub, &out);
        VkMemoryRequirements mem;
        vkGetImageMemoryRequirements(device, image, &mem);
        if (props.imageCompressionFlags != VK_IMAGE_COMPRESSION_DISABLED_EXT &&
            props.imageCompressionFlags != VK_IMAGE_COMPRESSION_DEFAULT_EXT)
            return 6;
        unsigned ubwc = props.imageCompressionFlags == VK_IMAGE_COMPRESSION_DEFAULT_EXT;
        printf("%d,%u,%u,%u,%" PRIu64 "\n", formats[i], storage, allow, ubwc, mem.size);
        if ((!allow && ubwc) || props.imageCompressionFixedRateFlags)
            return 7;
        vkDestroyImage(device, image, NULL);
    }
    vkDestroyDevice(device, NULL);
    vkDestroyInstance(instance, NULL);
    return 0;
}

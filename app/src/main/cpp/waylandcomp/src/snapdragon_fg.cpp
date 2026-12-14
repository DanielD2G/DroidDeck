#define VK_USE_PLATFORM_ANDROID_KHR
#include "snapdragon_fg.h"
#include <vulkan/vulkan.h>
#include <algorithm>
#include <cstring>
#include <memory>
#include <unistd.h>

extern "C" void droiddeck_log(const char *, const char *, ...) __attribute__((format(printf, 2, 3)));

namespace {
constexpr uint32_t lumaCode[] =
#include "snapdragon_luma.inc"
;
constexpr uint32_t cutCode[] =
#include "snapdragon_cut.inc"
;
constexpr uint32_t resolveCode[] =
#include "snapdragon_resolve.inc"
;
constexpr uint32_t interpolateCode[] =
#include "snapdragon_interpolate.inc"
;
constexpr VkFormat rgba = VK_FORMAT_R8G8B8A8_UNORM;
constexpr VkFormat vectors = VK_FORMAT_R16G16B16A16_SFLOAT;
constexpr VkImageLayout general = VK_IMAGE_LAYOUT_GENERAL;
constexpr VkImageSubresourceRange range{VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1};

#define CHECK(call) do { VkResult result = (call); if (result != VK_SUCCESS) { \
    droiddeck_log("framegen", "Adreno optical flow: %s failed (%d)", #call, int(result)); return false; } } while (0)

struct Adapter {
    VkInstance instance{};
    VkPhysicalDevice gpu{};
    uint32_t family{};
    VkPhysicalDeviceOpticalFlowPropertiesNV limits{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_OPTICAL_FLOW_PROPERTIES_NV};

    ~Adapter() { if (instance) vkDestroyInstance(instance, nullptr); }

    bool find() {
        VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
        app.apiVersion = VK_API_VERSION_1_3;
        VkInstanceCreateInfo ci{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
        ci.pApplicationInfo = &app;
        CHECK(vkCreateInstance(&ci, nullptr, &instance));
        uint32_t count = 1;
        CHECK(vkEnumeratePhysicalDevices(instance, &count, &gpu));
        if (!count) return false;
        VkPhysicalDeviceProperties props;
        vkGetPhysicalDeviceProperties(gpu, &props);
        if (props.vendorID != 0x5143 || props.apiVersion < VK_API_VERSION_1_3) return false;
        auto features = (PFN_vkGetPhysicalDeviceFeatures2)vkGetInstanceProcAddr(instance, "vkGetPhysicalDeviceFeatures2");
        auto properties = (PFN_vkGetPhysicalDeviceProperties2)vkGetInstanceProcAddr(instance, "vkGetPhysicalDeviceProperties2");
        auto formats = (PFN_vkGetPhysicalDeviceOpticalFlowImageFormatsNV)vkGetInstanceProcAddr(instance, "vkGetPhysicalDeviceOpticalFlowImageFormatsNV");
        if (!features || !properties || !formats) return false;
        VkPhysicalDeviceOpticalFlowFeaturesNV optical{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_OPTICAL_FLOW_FEATURES_NV};
        VkPhysicalDeviceFeatures2 caps{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_FEATURES_2, &optical};
        features(gpu, &caps);
        if (!optical.opticalFlow || !caps.features.shaderStorageImageExtendedFormats) return false;
        VkPhysicalDeviceProperties2 info{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, &limits};
        properties(gpu, &info);
        if (!(limits.supportedOutputGridSizes & VK_OPTICAL_FLOW_GRID_SIZE_8X8_BIT_NV)) return false;
        for (auto usage : {VK_OPTICAL_FLOW_USAGE_INPUT_BIT_NV, VK_OPTICAL_FLOW_USAGE_OUTPUT_BIT_NV}) {
            VkOpticalFlowImageFormatInfoNV query{VK_STRUCTURE_TYPE_OPTICAL_FLOW_IMAGE_FORMAT_INFO_NV, nullptr, (VkOpticalFlowUsageFlagsNV)usage};
            VkOpticalFlowImageFormatPropertiesNV types[32]{};
            for (auto &t : types) t.sType = VK_STRUCTURE_TYPE_OPTICAL_FLOW_IMAGE_FORMAT_PROPERTIES_NV;
            count = 32;
            CHECK(formats(gpu, &query, &count, types));
            const VkFormat required = usage == VK_OPTICAL_FLOW_USAGE_INPUT_BIT_NV ? VK_FORMAT_R8_UNORM : vectors;
            if (std::none_of(types, types + count, [required](const auto &t) { return t.format == required; })) return false;
        }
        VkQueueFamilyProperties families[32];
        count = 32;
        vkGetPhysicalDeviceQueueFamilyProperties(gpu, &count, families);
        constexpr auto needed = VK_QUEUE_COMPUTE_BIT | VK_QUEUE_OPTICAL_FLOW_BIT_NV;
        for (family = 0; family < count; family++)
            if ((families[family].queueFlags & needed) == needed) return true;
        return false;
    }
};

struct Image {
    VkImage handle{};
    VkDeviceMemory memory{};
    VkImageView view{};
    AHardwareBuffer *buffer{};
    bool storage{};

    void release(VkDevice device) {
        if (view) vkDestroyImageView(device, view, nullptr);
        if (handle) vkDestroyImage(device, handle, nullptr);
        if (memory) vkFreeMemory(device, memory, nullptr);
        if (buffer) AHardwareBuffer_release(buffer);
        *this = {};
    }
};

struct Engine : Adapter {
    VkDevice dev{};
    VkQueue queue{};
    VkPhysicalDeviceMemoryProperties memory{};
    PFN_vkGetAndroidHardwareBufferPropertiesANDROID ahbProps{};
    PFN_vkCreateOpticalFlowSessionNV createSession{};
    PFN_vkDestroyOpticalFlowSessionNV destroySession{};
    PFN_vkBindOpticalFlowSessionImageNV bind{};
    PFN_vkCmdOpticalFlowExecuteNV execute{};
    VkOpticalFlowSessionNV sessions[2]{};
    VkCommandPool pool{};
    VkCommandBuffer cmd{}, snapshotCmd{};
    PFN_vkImportSemaphoreFdKHR importFd{};
    PFN_vkGetSemaphoreFdKHR getFd{};
    VkSemaphore producer{}, original{}, midpoint{};
    bool pending{};
    VkFence fence{};
    VkDescriptorSetLayout setLayout{};
    VkDescriptorPool descriptors{};
    VkDescriptorSet set{};
    VkPipelineLayout layout{};
    VkPipeline luma{}, cut{}, resolve{}, interpolate{};
    VkSampler sampler{};
    Image cache[8], gray[2], flow[2], output, snapshot[2], cutMask, motion;
    uint32_t cursor{}, width{}, height{}, lw{}, lh{};
    bool history{};

    ~Engine() {
        if (!dev) return;
        vkDeviceWaitIdle(dev);
        for (auto s : sessions) if (s) destroySession(dev, s, nullptr);
        for (auto &i : cache) i.release(dev);
        for (auto &i : gray) i.release(dev);
        for (auto &i : flow) i.release(dev);
        output.release(dev);
        for (auto &i : snapshot) i.release(dev);
        cutMask.release(dev);
        motion.release(dev);
        vkDestroySemaphore(dev, producer, nullptr);
        vkDestroySemaphore(dev, original, nullptr);
        vkDestroySemaphore(dev, midpoint, nullptr);
        vkDestroyFence(dev, fence, nullptr);
        vkDestroyCommandPool(dev, pool, nullptr);
        vkDestroyPipeline(dev, interpolate, nullptr);
        vkDestroyPipeline(dev, resolve, nullptr);
        vkDestroyPipeline(dev, cut, nullptr);
        vkDestroyPipeline(dev, luma, nullptr);
        vkDestroyPipelineLayout(dev, layout, nullptr);
        vkDestroyDescriptorPool(dev, descriptors, nullptr);
        vkDestroyDescriptorSetLayout(dev, setLayout, nullptr);
        vkDestroySampler(dev, sampler, nullptr);
        vkDestroyDevice(dev, nullptr);
    }

    static constexpr VkImageUsageFlags sharedUsage = VK_IMAGE_USAGE_SAMPLED_BIT |
        VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
    uint64_t storageUsage{UINT64_MAX};
    bool routeLogged{};

    uint64_t requiredStorageUsage() {
        auto query = (PFN_vkGetPhysicalDeviceImageFormatProperties2)vkGetInstanceProcAddr(
            instance, "vkGetPhysicalDeviceImageFormatProperties2");
        if (!query) return UINT64_MAX;
        VkPhysicalDeviceExternalImageFormatInfo ext{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
            nullptr, VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID};
        VkPhysicalDeviceImageFormatInfo2 info{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, &ext,
            rgba, VK_IMAGE_TYPE_2D, VK_IMAGE_TILING_OPTIMAL, sharedUsage | VK_IMAGE_USAGE_STORAGE_BIT};
        VkAndroidHardwareBufferUsageANDROID usage{VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_USAGE_ANDROID};
        VkExternalImageFormatProperties external{VK_STRUCTURE_TYPE_EXTERNAL_IMAGE_FORMAT_PROPERTIES, &usage};
        VkImageFormatProperties2 result{VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2, &external};
        if (query(gpu, &info, &result) != VK_SUCCESS ||
            !(external.externalMemoryProperties.externalMemoryFeatures & VK_EXTERNAL_MEMORY_FEATURE_IMPORTABLE_BIT) ||
            result.imageFormatProperties.maxExtent.width < width || result.imageFormatProperties.maxExtent.height < height)
            return UINT64_MAX;
        return usage.androidHardwareBufferUsage;
    }

    bool image(Image &dst, uint32_t w, uint32_t h, VkFormat format, AHardwareBuffer *buffer = nullptr,
               bool storage = false) {
        VkExternalMemoryImageCreateInfo external{VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, nullptr,
            VK_EXTERNAL_MEMORY_HANDLE_TYPE_ANDROID_HARDWARE_BUFFER_BIT_ANDROID};
        VkImageCreateInfo ci{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, buffer ? &external : nullptr};
        ci.imageType = VK_IMAGE_TYPE_2D;
        ci.format = format;
        ci.extent = {w, h, 1};
        ci.mipLevels = ci.arrayLayers = 1;
        ci.samples = VK_SAMPLE_COUNT_1_BIT;
        ci.usage = buffer || &dst == &snapshot[0] || &dst == &snapshot[1] ? sharedUsage :
            VK_IMAGE_USAGE_STORAGE_BIT | VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
        if (storage) ci.usage |= VK_IMAGE_USAGE_STORAGE_BIT;
        CHECK(vkCreateImage(dev, &ci, nullptr, &dst.handle));
        VkImportAndroidHardwareBufferInfoANDROID import{VK_STRUCTURE_TYPE_IMPORT_ANDROID_HARDWARE_BUFFER_INFO_ANDROID, nullptr, buffer};
        VkMemoryDedicatedAllocateInfo dedicated{VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, &import, dst.handle};
        VkMemoryAllocateInfo alloc{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
        uint32_t mask;
        if (buffer) {
            VkAndroidHardwareBufferFormatPropertiesANDROID fmt{VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_FORMAT_PROPERTIES_ANDROID};
            VkAndroidHardwareBufferPropertiesANDROID props{VK_STRUCTURE_TYPE_ANDROID_HARDWARE_BUFFER_PROPERTIES_ANDROID, &fmt};
            CHECK(ahbProps(dev, buffer, &props));
            if (fmt.format != rgba) return false;
            if (storage && !(fmt.formatFeatures & VK_FORMAT_FEATURE_STORAGE_IMAGE_BIT)) return false;
            alloc.pNext = &dedicated;
            alloc.allocationSize = props.allocationSize;
            mask = props.memoryTypeBits;
        } else {
            VkMemoryRequirements req;
            vkGetImageMemoryRequirements(dev, dst.handle, &req);
            alloc.allocationSize = req.size;
            mask = req.memoryTypeBits;
        }
        if (!mask) return false;
        alloc.memoryTypeIndex = __builtin_ctz(mask);
        for (uint32_t j = 0; j < memory.memoryTypeCount; ++j)
            if ((mask & (1u << j)) && (memory.memoryTypes[j].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)) {
                alloc.memoryTypeIndex = j;
                break;
            }
        CHECK(vkAllocateMemory(dev, &alloc, nullptr, &dst.memory));
        CHECK(vkBindImageMemory(dev, dst.handle, dst.memory, 0));
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = dst.handle;
        vi.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vi.format = format;
        vi.subresourceRange = range;
        CHECK(vkCreateImageView(dev, &vi, nullptr, &dst.view));
        if (buffer) AHardwareBuffer_acquire(buffer);
        dst.buffer = buffer;
        dst.storage = storage;
        return true;
    }

    Image *acquire(AHardwareBuffer *buffer, Image *keep = nullptr) {
        for (auto &i : cache) if (i.buffer == buffer) return &i;
        Image *i;
        do { i = &cache[cursor++ % 8]; } while (i == keep);
        i->release(dev);
        if (keep && storageUsage != UINT64_MAX) {
            AHardwareBuffer_Desc desc{};
            AHardwareBuffer_describe(buffer, &desc);
            if ((desc.usage & storageUsage) == storageUsage) {
                if (image(*i, width, height, rgba, buffer, true)) return i;
                i->release(dev);
            }
        }
        return image(*i, width, height, rgba, buffer) ? i : nullptr;
    }

    bool pipeline(const uint32_t *code, size_t size, VkPipeline *dst) {
        VkShaderModuleCreateInfo ci{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO, nullptr, 0, size, code};
        VkShaderModule module{};
        CHECK(vkCreateShaderModule(dev, &ci, nullptr, &module));
        VkComputePipelineCreateInfo info{VK_STRUCTURE_TYPE_COMPUTE_PIPELINE_CREATE_INFO};
        info.layout = layout;
        info.stage = {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_COMPUTE_BIT, module, "main"};
        VkResult r = vkCreateComputePipelines(dev, VK_NULL_HANDLE, 1, &info, nullptr, dst);
        vkDestroyShaderModule(dev, module, nullptr);
        CHECK(r);
        return true;
    }

    bool init(uint32_t w, uint32_t h) {
        if (!find()) return false;
        width = w;
        height = h;
        lw = std::max(limits.minWidth, ((w + 15) / 16) * 8);
        lh = std::max(limits.minHeight, ((h + 15) / 16) * 8);
        if (lw > limits.maxWidth || lh > limits.maxHeight || lw % 8 || lh % 8) return false;
        float priority = 0.5f;
        VkDeviceQueueCreateInfo qi{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO, nullptr, 0, family, 1, &priority};
        VkPhysicalDeviceOpticalFlowFeaturesNV opt{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_OPTICAL_FLOW_FEATURES_NV, nullptr, VK_TRUE};
        VkPhysicalDeviceSynchronization2Features sync{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SYNCHRONIZATION_2_FEATURES, &opt, VK_TRUE};
        const char *exts[] = {"VK_NV_optical_flow", "VK_KHR_synchronization2", "VK_EXT_queue_family_foreign",
                              "VK_ANDROID_external_memory_android_hardware_buffer", "VK_KHR_external_semaphore_fd"};
        VkPhysicalDeviceFeatures features{};
        features.shaderStorageImageExtendedFormats = VK_TRUE;
        VkDeviceCreateInfo dc{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, &sync, 0, 1, &qi, 0, nullptr, 5, exts, &features};
        CHECK(vkCreateDevice(gpu, &dc, nullptr, &dev));
        vkGetDeviceQueue(dev, family, 0, &queue);
        vkGetPhysicalDeviceMemoryProperties(gpu, &memory);
        ahbProps = (PFN_vkGetAndroidHardwareBufferPropertiesANDROID)vkGetDeviceProcAddr(dev, "vkGetAndroidHardwareBufferPropertiesANDROID");
        createSession = (PFN_vkCreateOpticalFlowSessionNV)vkGetDeviceProcAddr(dev, "vkCreateOpticalFlowSessionNV");
        destroySession = (PFN_vkDestroyOpticalFlowSessionNV)vkGetDeviceProcAddr(dev, "vkDestroyOpticalFlowSessionNV");
        bind = (PFN_vkBindOpticalFlowSessionImageNV)vkGetDeviceProcAddr(dev, "vkBindOpticalFlowSessionImageNV");
        execute = (PFN_vkCmdOpticalFlowExecuteNV)vkGetDeviceProcAddr(dev, "vkCmdOpticalFlowExecuteNV");
        if (!ahbProps || !createSession || !destroySession || !bind || !execute) return false;
        importFd = (PFN_vkImportSemaphoreFdKHR)vkGetDeviceProcAddr(dev, "vkImportSemaphoreFdKHR");
        getFd = (PFN_vkGetSemaphoreFdKHR)vkGetDeviceProcAddr(dev, "vkGetSemaphoreFdKHR");
        if (!importFd || !getFd) return false;
        VkSemaphoreCreateInfo sem{VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO};
        CHECK(vkCreateSemaphore(dev, &sem, nullptr, &producer));
        VkExportSemaphoreCreateInfo exportable{VK_STRUCTURE_TYPE_EXPORT_SEMAPHORE_CREATE_INFO, nullptr,
            VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT};
        sem.pNext = &exportable;
        CHECK(vkCreateSemaphore(dev, &sem, nullptr, &original));
        CHECK(vkCreateSemaphore(dev, &sem, nullptr, &midpoint));
        VkOpticalFlowSessionCreateInfoNV oc{VK_STRUCTURE_TYPE_OPTICAL_FLOW_SESSION_CREATE_INFO_NV};
        oc.width = lw;
        oc.height = lh;
        oc.imageFormat = VK_FORMAT_R8_UNORM;
        oc.flowVectorFormat = vectors;
        oc.outputGridSize = VK_OPTICAL_FLOW_GRID_SIZE_8X8_BIT_NV;
        oc.performanceLevel = VK_OPTICAL_FLOW_PERFORMANCE_LEVEL_FAST_NV;
        for (auto &s : sessions) CHECK(createSession(dev, &oc, nullptr, &s));
        for (auto &g : gray) if (!image(g, lw, lh, VK_FORMAT_R8_UNORM)) return false;
        for (auto &v : flow) if (!image(v, lw / 8, lh / 8, vectors)) return false;
        for (auto &c : snapshot) if (!image(c, w, h, rgba)) return false;
        storageUsage = requiredStorageUsage();
        if (!image(motion, lw / 2, lh / 2, vectors) ||
            !image(cutMask, 1, 1, VK_FORMAT_R8_UNORM)) return false;
        VkCommandPoolCreateInfo pc{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, nullptr, VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, family};
        CHECK(vkCreateCommandPool(dev, &pc, nullptr, &pool));
        VkCommandBufferAllocateInfo ca{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO, nullptr, pool, VK_COMMAND_BUFFER_LEVEL_PRIMARY, 1};
        CHECK(vkAllocateCommandBuffers(dev, &ca, &cmd));
        CHECK(vkAllocateCommandBuffers(dev, &ca, &snapshotCmd));
        VkFenceCreateInfo fc{VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
        CHECK(vkCreateFence(dev, &fc, nullptr, &fence));
        VkSamplerCreateInfo sc{VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO};
        sc.magFilter = sc.minFilter = VK_FILTER_LINEAR;
        sc.addressModeU = sc.addressModeV = sc.addressModeW = VK_SAMPLER_ADDRESS_MODE_CLAMP_TO_EDGE;
        CHECK(vkCreateSampler(dev, &sc, nullptr, &sampler));
        VkDescriptorSetLayoutBinding slots[bindingCount]{};
        for (uint32_t i = 0; i < bindingCount; i++)
            slots[i] = {i, descriptor(i), 1, VK_SHADER_STAGE_COMPUTE_BIT};
        VkDescriptorSetLayoutCreateInfo sl{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, nullptr, 0, bindingCount, slots};
        CHECK(vkCreateDescriptorSetLayout(dev, &sl, nullptr, &setLayout));
        VkDescriptorPoolSize sizes[] = {{VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, bindingCount - 4}, {VK_DESCRIPTOR_TYPE_STORAGE_IMAGE, 4}};
        VkDescriptorPoolCreateInfo dp{VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO, nullptr, 0, 1, 2, sizes};
        CHECK(vkCreateDescriptorPool(dev, &dp, nullptr, &descriptors));
        VkDescriptorSetAllocateInfo sa{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO, nullptr, descriptors, 1, &setLayout};
        CHECK(vkAllocateDescriptorSets(dev, &sa, &set));
        VkPipelineLayoutCreateInfo pl{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO, nullptr, 0, 1, &setLayout};
        CHECK(vkCreatePipelineLayout(dev, &pl, nullptr, &layout));
        if (!pipeline(lumaCode, sizeof(lumaCode), &luma) || !pipeline(cutCode, sizeof(cutCode), &cut) ||
            !pipeline(resolveCode, sizeof(resolveCode), &resolve) ||
            !pipeline(interpolateCode, sizeof(interpolateCode), &interpolate)) return false;
        droiddeck_log("framegen", "Snapdragon 2x: bidirectional Adreno VK_NV_optical_flow, R8 %ux%u, output %ux%u", lw, lh, w, h);
        return true;
    }

    static constexpr uint32_t bindingCount = 12;

    static VkDescriptorType descriptor(uint32_t i) {
        return i == 1 || i == 4 || i == 8 || i == 10 ? VK_DESCRIPTOR_TYPE_STORAGE_IMAGE : VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER;
    }

    void barrier(Image &i, VkImageLayout old, VkAccessFlags src, VkAccessFlags dst,
                 uint32_t from = VK_QUEUE_FAMILY_IGNORED, uint32_t to = VK_QUEUE_FAMILY_IGNORED) {
        VkImageMemoryBarrier b{VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER, nullptr, src, dst, old, general, from, to, i.handle, range};
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT,
                             0, 0, nullptr, 0, nullptr, 1, &b);
    }

    void dispatch(VkPipeline pass, uint32_t w, uint32_t h) {
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, pass);
        vkCmdBindDescriptorSets(cmd, VK_PIPELINE_BIND_POINT_COMPUTE, layout, 0, 1, &set, 0, nullptr);
        vkCmdDispatch(cmd, (w + 15) / 16, (h + 7) / 8, 1);
    }

    bool exportSync(VkSemaphore sem, int *fd) {
        VkSemaphoreGetFdInfoKHR info{VK_STRUCTURE_TYPE_SEMAPHORE_GET_FD_INFO_KHR, nullptr, sem,
            VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT};
        CHECK(getFd(dev, &info, fd));
        return true;
    }

    bool run(AHardwareBuffer *real, AHardwareBuffer *next, int *ready, int *extra) {
        Image *src = acquire(real);
        Image *dst = history && next ? acquire(next, src) : nullptr;
        if (!src || (history && next && !dst)) return false;
        Image *target = dst && dst->storage ? dst : &output;
        if (dst) {
            if (!target->handle && !image(output, width, height, rgba)) return false;
            if (!routeLogged) {
                droiddeck_log("framegen", "Adreno midpoint output: %s", dst->storage ? "AHB storage" : "copy");
                routeLogged = true;
            }
            // This driver reports displacement from REFERENCE to INPUT.
            for (unsigned i = 0; i < 2; ++i) {
                CHECK(bind(dev, sessions[i], VK_OPTICAL_FLOW_SESSION_BINDING_POINT_INPUT_NV, gray[1-i].view, general));
                CHECK(bind(dev, sessions[i], VK_OPTICAL_FLOW_SESSION_BINDING_POINT_REFERENCE_NV, gray[i].view, general));
                CHECK(bind(dev, sessions[i], VK_OPTICAL_FLOW_SESSION_BINDING_POINT_FLOW_VECTOR_NV, flow[i].view, general));
            }
        }
        Image *images[] = {&snapshot[1], &gray[1], &gray[0], &flow[0], target, &gray[1],
                           &snapshot[0], &flow[1], &cutMask, &cutMask, &motion, &motion};
        static_assert(sizeof(images) / sizeof(*images) == bindingCount);
        VkDescriptorImageInfo info[bindingCount]{};
        VkWriteDescriptorSet writes[bindingCount]{};
        uint32_t count = 0;
        for (uint32_t j = 0; j < bindingCount; j++) {
            if (j == 4 && !dst) continue;
            info[j] = {sampler, images[j]->view, general};
            writes[count++] = {VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET, nullptr, set, j, 0, 1, descriptor(j), &info[j]};
        }
        vkUpdateDescriptorSets(dev, count, writes, 0, nullptr);
        VkCommandBufferBeginInfo begin{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        // Release the producer image to the panel as soon as the private copy is complete.
        std::swap(cmd, snapshotCmd);
        CHECK(vkResetCommandBuffer(cmd, 0));
        CHECK(vkBeginCommandBuffer(cmd, &begin));
        barrier(*src, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_TRANSFER_READ_BIT, VK_QUEUE_FAMILY_FOREIGN_EXT, family);
        barrier(snapshot[1], VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_TRANSFER_WRITE_BIT);
        VkImageCopy rect{};
        rect.srcSubresource = rect.dstSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
        rect.extent = {width, height, 1};
        vkCmdCopyImage(cmd, src->handle, general, snapshot[1].handle, general, 1, &rect);
        barrier(*src, general, VK_ACCESS_TRANSFER_READ_BIT, 0, family, VK_QUEUE_FAMILY_FOREIGN_EXT);
        CHECK(vkEndCommandBuffer(cmd));
        std::swap(cmd, snapshotCmd);
        CHECK(vkResetCommandBuffer(cmd, 0));
        CHECK(vkBeginCommandBuffer(cmd, &begin));
        barrier(snapshot[1], general, VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
        barrier(gray[1], VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_SHADER_WRITE_BIT);
        dispatch(luma, lw, lh);
        barrier(gray[1], general, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_MEMORY_READ_BIT);
        if (dst) {
            VkOpticalFlowExecuteInfoNV ex{VK_STRUCTURE_TYPE_OPTICAL_FLOW_EXECUTE_INFO_NV};
            ex.flags = VK_OPTICAL_FLOW_EXECUTE_DISABLE_TEMPORAL_HINTS_BIT_NV;
            for (unsigned i = 0; i < 2; ++i) {
                barrier(flow[i], VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_MEMORY_WRITE_BIT);
                execute(cmd, sessions[i], &ex);
                barrier(flow[i], general, VK_ACCESS_MEMORY_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
            }
            barrier(cutMask, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_SHADER_WRITE_BIT);
            dispatch(cut, 16, 8);
            barrier(cutMask, general, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
            barrier(motion, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_SHADER_WRITE_BIT);
            dispatch(resolve, lw / 2, lh / 2);
            barrier(motion, general, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_SHADER_READ_BIT);
            if (dst->storage)
                barrier(*dst, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_SHADER_WRITE_BIT, VK_QUEUE_FAMILY_FOREIGN_EXT, family);
            else
                barrier(output, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_SHADER_WRITE_BIT);
            dispatch(interpolate, width, height);
            if (!dst->storage) {
                barrier(output, general, VK_ACCESS_SHADER_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT);
                barrier(*dst, VK_IMAGE_LAYOUT_UNDEFINED, 0, VK_ACCESS_TRANSFER_WRITE_BIT, VK_QUEUE_FAMILY_FOREIGN_EXT, family);
                vkCmdCopyImage(cmd, output.handle, general, dst->handle, general, 1, &rect);
            }
            barrier(*dst, general, dst->storage ? VK_ACCESS_SHADER_WRITE_BIT : VK_ACCESS_TRANSFER_WRITE_BIT,
                    0, family, VK_QUEUE_FAMILY_FOREIGN_EXT);
        }
        CHECK(vkEndCommandBuffer(cmd));
        CHECK(vkResetFences(dev, 1, &fence));
        VkSubmitInfo submits[2]{{VK_STRUCTURE_TYPE_SUBMIT_INFO}, {VK_STRUCTURE_TYPE_SUBMIT_INFO}};
        VkPipelineStageFlags stage = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
        if (*ready >= 0) {
            int fd = dup(*ready);
            if (fd < 0) return false;
            VkImportSemaphoreFdInfoKHR input{VK_STRUCTURE_TYPE_IMPORT_SEMAPHORE_FD_INFO_KHR, nullptr,
                producer, VK_SEMAPHORE_IMPORT_TEMPORARY_BIT, VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT, fd};
            if (importFd(dev, &input) != VK_SUCCESS) { close(fd); return false; }
            submits[0].waitSemaphoreCount = 1;
            submits[0].pWaitSemaphores = &producer;
            submits[0].pWaitDstStageMask = &stage;
        }
        submits[0].commandBufferCount = 1;
        submits[0].pCommandBuffers = &snapshotCmd;
        submits[0].signalSemaphoreCount = 1;
        submits[0].pSignalSemaphores = &original;
        submits[1].commandBufferCount = 1;
        submits[1].pCommandBuffers = &cmd;
        submits[1].signalSemaphoreCount = 1;
        submits[1].pSignalSemaphores = &midpoint;
        CHECK(vkQueueSubmit(queue, 2, submits, fence));
        pending = true;
        int originalFd = -1;
        if (!exportSync(original, &originalFd)) return false;
        if (!exportSync(midpoint, extra)) {
            if (originalFd >= 0) close(originalFd);
            return false;
        }
        if (*ready >= 0) close(*ready);
        *ready = originalFd;
        std::swap(gray[0], gray[1]);
        std::swap(snapshot[0], snapshot[1]);
        history = true;
        return true;
    }
};

std::unique_ptr<Engine> engine;
}

int snapdragon_supported(void) {
    static const bool supported = Adapter{}.find();
    return supported;
}

void snapdragon_stop(void) { engine.reset(); }
void snapdragon_reset(void) { if (engine) engine->history = false; }

int snapdragon_frame(AHardwareBuffer *real, AHardwareBuffer *next, int *ready, int *extra) {
    *extra = -1;
    if (!real || real == next) return -1;
    AHardwareBuffer_Desc desc{};
    AHardwareBuffer_describe(real, &desc);
    if (desc.format != AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM || desc.layers != 1) return -1;
    if (next) {
        AHardwareBuffer_Desc dst{};
        AHardwareBuffer_describe(next, &dst);
        if (dst.width != desc.width || dst.height != desc.height || dst.format != desc.format || dst.layers != 1) return -1;
    }
    if (!engine || engine->width != desc.width || engine->height != desc.height) {
        engine.reset(new Engine);
        if (!engine->init(desc.width, desc.height)) { snapdragon_stop(); return -1; }
    }
    if (engine->pending) {
        VkResult r = vkGetFenceStatus(engine->dev, engine->fence);
        if (r == VK_NOT_READY) { snapdragon_reset(); return 0; }
        if (r != VK_SUCCESS) { snapdragon_stop(); return -1; }
    }
    const bool generated = engine->history && next;
    if (!engine->run(real, next, ready, extra)) { snapdragon_stop(); return -1; }
    return generated ? 1 : 0;
}

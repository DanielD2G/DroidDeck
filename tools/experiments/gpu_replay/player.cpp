#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <time.h>
#include <vector>
#include <vulkan/vulkan.h>

#define REQUIRE(cond)                                                                                      \
    do {                                                                                                   \
        if (!(cond)) {                                                                                     \
            fprintf(stderr, "Invalid replay at line %d: %s\n", __LINE__, #cond);                           \
            exit(2);                                                                                       \
        }                                                                                                  \
    } while (0)
#define VK(call)                                                                                           \
    do {                                                                                                   \
        VkResult r = (call);                                                                               \
        if (r != VK_SUCCESS) {                                                                             \
            fprintf(stderr, "Vulkan failed at line %d: %s = %d\n", __LINE__, #call, r);                    \
            exit(3);                                                                                       \
        }                                                                                                  \
    } while (0)
#define EXT(name)                                                                                          \
    auto name = (PFN_##name)vkGetDeviceProcAddr(device, #name);                                            \
    REQUIRE(name)
using u32 = uint32_t;
using u64 = uint64_t;
constexpr u32 W = 1920, H = 1080, streams = 11, slots = 10;
struct Draw {
    u32 count, instances, vertex, base, indexBytes, pc[7], stride[streams], ids[1 + streams + slots];
};
struct Slice {
    u64 offset, size;
};
static VkPhysicalDevice gpu;
static VkDevice device;
static VkDeviceMemory allocate(VkMemoryRequirements req, VkMemoryPropertyFlags flags, bool address) {
    VkPhysicalDeviceMemoryProperties props;
    vkGetPhysicalDeviceMemoryProperties(gpu, &props);
    VkMemoryAllocateFlagsInfo extra{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_FLAGS_INFO};
    extra.flags = VK_MEMORY_ALLOCATE_DEVICE_ADDRESS_BIT;
    VkMemoryAllocateInfo info{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    if (address)
        info.pNext = &extra;
    info.allocationSize = req.size;
    for (u32 i = 0; i < props.memoryTypeCount; i++) {
        if (!(req.memoryTypeBits & (1u << i)) || (props.memoryTypes[i].propertyFlags & flags) != flags)
            continue;
        info.memoryTypeIndex = i;
        VkDeviceMemory m;
        VK(vkAllocateMemory(device, &info, nullptr, &m));
        return m;
    }
    exit(4);
}
struct Buffer {
    VkBuffer buffer;
    VkDeviceMemory memory;
    uint8_t *ptr;
    VkDeviceAddress address;
    Buffer(u64 size, VkBufferUsageFlags usage) {
        VkBufferCreateInfo c{VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
        c.size = size;
        c.usage = usage | VK_BUFFER_USAGE_SHADER_DEVICE_ADDRESS_BIT;
        VK(vkCreateBuffer(device, &c, nullptr, &buffer));
        VkMemoryRequirements req;
        vkGetBufferMemoryRequirements(device, buffer, &req);
        memory =
            allocate(req, VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT, true);
        VK(vkBindBufferMemory(device, buffer, memory, 0));
        void *data;
        VK(vkMapMemory(device, memory, 0, VK_WHOLE_SIZE, 0, &data));
        ptr = (uint8_t *)data;
        VkBufferDeviceAddressInfo info{VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO};
        info.buffer = buffer;
        address = vkGetBufferDeviceAddress(device, &info);
        REQUIRE(address);
    }
    void release() {
        vkUnmapMemory(device, memory);
        vkDestroyBuffer(device, buffer, nullptr);
        vkFreeMemory(device, memory, nullptr);
    }
};
static VkShaderModule shader(const char *path) {
    FILE *f = fopen(path, "rb");
    REQUIRE(f);
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    rewind(f);
    REQUIRE(size > 0 && size < 2 * 1024 * 1024 && size % 4 == 0);
    std::vector<u32> data(size / 4);
    REQUIRE(fread(data.data(), size, 1, f) == 1);
    fclose(f);
    VkShaderModuleCreateInfo info{VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO};
    info.codeSize = size;
    info.pCode = data.data();
    VkShaderModule result;
    VK(vkCreateShaderModule(device, &info, nullptr, &result));
    return result;
}
static u64 boot() {
    timespec ts;
    clock_gettime(CLOCK_BOOTTIME, &ts);
    return ts.tv_sec * 1000000000ull + ts.tv_nsec;
}
extern "C" int run(u32 times) {
    REQUIRE(times > 0 && times <= 2000);
    VkInstance instance;
    VkApplicationInfo app{VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.apiVersion = VK_API_VERSION_1_3;
    VkInstanceCreateInfo ic{VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    ic.pApplicationInfo = &app;
    VK(vkCreateInstance(&ic, nullptr, &instance));
    u32 n = 1;
    VK(vkEnumeratePhysicalDevices(instance, &n, &gpu));
    VkPhysicalDeviceDescriptorBufferPropertiesEXT sizes{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_PROPERTIES_EXT};
    VkPhysicalDeviceProperties2 props{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PROPERTIES_2, &sizes};
    vkGetPhysicalDeviceProperties2(gpu, &props);
    VkPhysicalDeviceVulkan13Features v13{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES};
    v13.dynamicRendering = true;
    v13.synchronization2 = true;
    VkPhysicalDeviceVulkan12Features v12{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_2_FEATURES, &v13};
    v12.scalarBlockLayout = true;
    v12.bufferDeviceAddress = true;
    v12.vulkanMemoryModel = true;
    v12.descriptorBindingPartiallyBound = true;
    v12.runtimeDescriptorArray = true;
    VkPhysicalDeviceVulkan11Features v11{VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_1_FEATURES, &v12};
    v11.shaderDrawParameters = true;
    VkPhysicalDeviceDescriptorBufferFeaturesEXT db{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_DESCRIPTOR_BUFFER_FEATURES_EXT, &v11};
    db.descriptorBuffer = true;
    VkPhysicalDeviceMutableDescriptorTypeFeaturesEXT md{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_MUTABLE_DESCRIPTOR_TYPE_FEATURES_EXT, &db};
    md.mutableDescriptorType = true;
    VkPhysicalDeviceRobustness2FeaturesEXT robust{
        VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_ROBUSTNESS_2_FEATURES_EXT, &md};
    robust.robustBufferAccess2 = true;
    const char *ext[] = {VK_EXT_ROBUSTNESS_2_EXTENSION_NAME, VK_EXT_MUTABLE_DESCRIPTOR_TYPE_EXTENSION_NAME,
                         VK_EXT_DESCRIPTOR_BUFFER_EXTENSION_NAME};
    VkPhysicalDeviceFeatures features{};
    features.pipelineStatisticsQuery = true;
    features.robustBufferAccess = true;
    features.shaderStorageBufferArrayDynamicIndexing = true;
    features.shaderUniformBufferArrayDynamicIndexing = true;
    float priority = 1;
    VkDeviceQueueCreateInfo q{VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    q.queueCount = 1;
    q.pQueuePriorities = &priority;
    VkDeviceCreateInfo dc{VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, &robust};
    dc.enabledExtensionCount = 3;
    dc.ppEnabledExtensionNames = ext;
    dc.pEnabledFeatures = &features;
    dc.queueCreateInfoCount = 1;
    dc.pQueueCreateInfos = &q;
    VK(vkCreateDevice(gpu, &dc, nullptr, &device));
    REQUIRE(getenv("DD_ICD_LIBRARY") && dlopen(getenv("DD_ICD_LIBRARY"), RTLD_NOW | RTLD_NOLOAD));
    VkQueue queue;
    vkGetDeviceQueue(device, 0, 0, &queue);
    EXT(vkGetDescriptorEXT);
    EXT(vkCmdBindDescriptorBuffersEXT);
    EXT(vkCmdSetDescriptorBufferOffsetsEXT);
    EXT(vkGetDescriptorSetLayoutSizeEXT);
    FILE *fp = fopen("draws.bin", "rb");
    REQUIRE(fp);
    u32 head[4];
    REQUIRE(fread(head, sizeof(head), 1, fp) == 1);
    REQUIRE(head[0] == 0x31564444 && head[1] && head[1] <= 48 && head[2] && head[2] <= 1100 && head[3] &&
            head[3] < 512u * 1024 * 1024);
    std::vector<Draw> draws(head[1]);
    std::vector<Slice> slices(head[2]);
    REQUIRE(fread(draws.data(), sizeof(Draw), draws.size(), fp) == draws.size());
    REQUIRE(fread(slices.data(), sizeof(Slice), slices.size(), fp) == slices.size());
    Buffer data(head[3], VK_BUFFER_USAGE_UNIFORM_BUFFER_BIT | VK_BUFFER_USAGE_STORAGE_BUFFER_BIT |
                             VK_BUFFER_USAGE_VERTEX_BUFFER_BIT | VK_BUFFER_USAGE_INDEX_BUFFER_BIT);
    REQUIRE(fread(data.ptr, head[3], 1, fp) == 1 && fgetc(fp) == EOF);
    fclose(fp);
    for (const auto &s : slices)
        REQUIRE(s.size && s.size <= head[3] && s.offset <= head[3] - s.size);
    VkDescriptorSetLayout layouts[3];
    VkDescriptorSetLayoutCreateInfo lc{VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO};
    lc.flags = VK_DESCRIPTOR_SET_LAYOUT_CREATE_DESCRIPTOR_BUFFER_BIT_EXT;
    // Keep the captured SSBO table in slot 2 when Turnip compacts empty sets.
    VkDescriptorSetLayoutBinding placeholder{0, VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, 1,
                                             VK_SHADER_STAGE_FRAGMENT_BIT, nullptr};
    lc.bindingCount = 1;
    lc.pBindings = &placeholder;
    for (int i = 0; i < 2; i++)
        VK(vkCreateDescriptorSetLayout(device, &lc, nullptr, &layouts[i]));
    const VkDescriptorType types[] = {VK_DESCRIPTOR_TYPE_STORAGE_BUFFER, VK_DESCRIPTOR_TYPE_UNIFORM_BUFFER};
    VkMutableDescriptorTypeListEXT list{2, types};
    VkMutableDescriptorTypeCreateInfoEXT mutableInfo{
        VK_STRUCTURE_TYPE_MUTABLE_DESCRIPTOR_TYPE_CREATE_INFO_EXT, nullptr, 1, &list};
    VkDescriptorBindingFlags bindingFlags = VK_DESCRIPTOR_BINDING_PARTIALLY_BOUND_BIT;
    VkDescriptorSetLayoutBindingFlagsCreateInfo flags{
        VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_BINDING_FLAGS_CREATE_INFO, &mutableInfo, 1, &bindingFlags};
    VkDescriptorSetLayoutBinding binding{0, VK_DESCRIPTOR_TYPE_MUTABLE_EXT, 32, VK_SHADER_STAGE_VERTEX_BIT,
                                         nullptr};
    lc.pNext = &flags;
    lc.bindingCount = 1;
    lc.pBindings = &binding;
    VK(vkCreateDescriptorSetLayout(device, &lc, nullptr, &layouts[2]));
    VkDeviceSize table;
    vkGetDescriptorSetLayoutSizeEXT(device, layouts[2], &table);
    size_t size =
        std::max(sizes.robustStorageBufferDescriptorSize, sizes.robustUniformBufferDescriptorSize);
    REQUIRE(table == 32 * size && table % sizes.descriptorBufferOffsetAlignment == 0);
    Buffer descriptors(table * draws.size(), VK_BUFFER_USAGE_RESOURCE_DESCRIPTOR_BUFFER_BIT_EXT);
    memset(descriptors.ptr, 0, table * draws.size());
    const u32 positions[slots] = {0, 1, 13, 14, 17, 18, 19, 22, 23, 27};
    for (size_t i = 0; i < draws.size(); i++) {
        auto &d = draws[i];
        for (auto id : d.ids)
            REQUIRE(id < slices.size());
        REQUIRE(d.instances && d.count && (d.indexBytes == 2 || d.indexBytes == 4) &&
                slices[d.ids[0]].size == u64(d.count) * d.indexBytes);
        REQUIRE(slices[d.ids[0]].offset % d.indexBytes == 0);
        d.pc[2] = 0;
        d.pc[3] = 1;
        d.pc[4] = 16;
        for (u32 j = 0; j < slots; j++) {
            const auto &s = slices[d.ids[1 + streams + j]];
            REQUIRE(s.offset % 256 == 0);
            bool ubo = j >= 1 && j <= 3;
            VkDescriptorAddressInfoEXT addr{VK_STRUCTURE_TYPE_DESCRIPTOR_ADDRESS_INFO_EXT, nullptr,
                                            data.address + s.offset, s.size, VK_FORMAT_UNDEFINED};
            VkDescriptorGetInfoEXT desc{VK_STRUCTURE_TYPE_DESCRIPTOR_GET_INFO_EXT};
            desc.type = types[ubo];
            if (ubo)
                desc.data.pUniformBuffer = &addr;
            else
                desc.data.pStorageBuffer = &addr;
            vkGetDescriptorEXT(device, &desc,
                               ubo ? sizes.robustUniformBufferDescriptorSize
                                   : sizes.robustStorageBufferDescriptorSize,
                               descriptors.ptr + table * i + positions[j] * size);
        }
    }
    VkPipelineLayout layout;
    VkPushConstantRange pc{VK_SHADER_STAGE_ALL_GRAPHICS, 0, 28};
    VkPipelineLayoutCreateInfo pi{VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO};
    pi.setLayoutCount = 3;
    pi.pSetLayouts = layouts;
    pi.pushConstantRangeCount = 1;
    pi.pPushConstantRanges = &pc;
    VK(vkCreatePipelineLayout(device, &pi, nullptr, &layout));
    bool mrt = getenv("DD_MRT") != nullptr;
    VkShaderModule vs = shader(getenv("DD_SHADER") ? getenv("DD_SHADER") : "vs.spv"),
                   fs = shader(mrt ? "mrt.spv" : "verify.spv");
    VkPipelineShaderStageCreateInfo stages[2] = {
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_VERTEX_BIT, vs,
         "main", nullptr},
        {VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO, nullptr, 0, VK_SHADER_STAGE_FRAGMENT_BIT, fs,
         "main", nullptr}};
    VkVertexInputBindingDescription bindings[streams];
    VkVertexInputAttributeDescription attrs[streams];
    const VkFormat formats[] = {VK_FORMAT_R16G16B16A16_SNORM,
                                VK_FORMAT_R16_SFLOAT,
                                VK_FORMAT_A2B10G10R10_UNORM_PACK32,
                                VK_FORMAT_A2B10G10R10_UNORM_PACK32,
                                VK_FORMAT_R16G16_SFLOAT,
                                VK_FORMAT_R16G16B16A16_SFLOAT,
                                VK_FORMAT_R16G16B16A16_SFLOAT,
                                VK_FORMAT_R16G16B16A16_SFLOAT,
                                VK_FORMAT_R16G16B16A16_SFLOAT,
                                VK_FORMAT_R8_UINT,
                                VK_FORMAT_R8G8B8A8_UNORM};
    static_assert(sizeof(Draw) == 45 * sizeof(u32));
    const u32 loops = getenv("DD_DRAW_LOOPS") ? atoi(getenv("DD_DRAW_LOOPS")) : 1;
    REQUIRE(loops && loops <= 78 && draws.size() * loops <= 256);
    const bool merge = getenv("DD_MERGE_STREAMS") != nullptr;
    u32 leaders[streams] = {}, active = 0;
    for (u32 i = 0; i < streams; i++) {
        u32 k = 0, delta = 0;
        for (; merge && k < active; k++) {
            u32 j = leaders[k];
            auto first = slices[draws[0].ids[1 + i]].offset;
            auto start = slices[draws[0].ids[1 + j]].offset;
            if (first < start || first - start >= draws[0].stride[j])
                continue;
            bool ok = true;
            for (auto &d : draws) {
                auto a = slices[d.ids[1 + i]], b = slices[d.ids[1 + j]];
                ok &= d.stride[i] == d.stride[j] && a.offset == b.offset + (first - start) &&
                      a.size + first - start <= b.size;
            }
            if (ok) {
                delta = first - start;
                break;
            }
        }
        if (!merge)
            k = active;
        if (k == active) {
            leaders[active++] = i;
            bindings[k] = {k, draws[0].stride[i], VK_VERTEX_INPUT_RATE_VERTEX};
        }
        attrs[i] = {i + 1, k, formats[i], delta};
    }
    printf("streams %u\n", active);
    VkPipelineVertexInputStateCreateInfo vi{VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO};
    vi.vertexBindingDescriptionCount = active;
    vi.vertexAttributeDescriptionCount = streams;
    vi.pVertexBindingDescriptions = bindings;
    vi.pVertexAttributeDescriptions = attrs;
    VkPipelineInputAssemblyStateCreateInfo ia{VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO};
    ia.topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    VkViewport vp{0, float(H), float(W), -float(H), 0, 1};
    VkRect2D area{{0, 0}, {W, H}};
    VkPipelineViewportStateCreateInfo viewport{VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO};
    viewport.viewportCount = 1;
    viewport.pViewports = &vp;
    viewport.scissorCount = 1;
    viewport.pScissors = &area;
    VkPipelineRasterizationStateCreateInfo raster{
        VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO};
    raster.lineWidth = 1;
    VkPipelineMultisampleStateCreateInfo ms{VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO};
    ms.rasterizationSamples = VK_SAMPLE_COUNT_1_BIT;
    u32 colors = mrt ? 5 : 1, total = mrt ? 6 : 1;
    VkPipelineColorBlendAttachmentState attachment[5]{};
    for (auto &a : attachment)
        a.colorWriteMask = 15;
    VkPipelineColorBlendStateCreateInfo blend{VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO};
    blend.attachmentCount = colors;
    blend.pAttachments = attachment;
    VkDynamicState stride = VK_DYNAMIC_STATE_VERTEX_INPUT_BINDING_STRIDE;
    VkPipelineDynamicStateCreateInfo dyn{VK_STRUCTURE_TYPE_PIPELINE_DYNAMIC_STATE_CREATE_INFO};
    dyn.dynamicStateCount = 1;
    dyn.pDynamicStates = &stride;
    VkFormat formatsRT[] = {VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R16G16B16A16_UNORM,
                            VK_FORMAT_R8G8B8A8_UNORM, VK_FORMAT_R8G8_UNORM,
                            VK_FORMAT_R16G16_SFLOAT,  VK_FORMAT_D32_SFLOAT_S8_UINT};
    VkPipelineDepthStencilStateCreateInfo depth{VK_STRUCTURE_TYPE_PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO};
    depth.depthTestEnable = mrt;
    depth.depthCompareOp = VK_COMPARE_OP_EQUAL;
    depth.stencilTestEnable = mrt;
    depth.front = depth.back = {
        VK_STENCIL_OP_KEEP, VK_STENCIL_OP_REPLACE, VK_STENCIL_OP_KEEP, VK_COMPARE_OP_ALWAYS, 255, 255, 0};
    VkPipelineRenderingCreateInfo rendering{VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO};
    rendering.colorAttachmentCount = colors;
    rendering.pColorAttachmentFormats = formatsRT;
    if (mrt)
        rendering.depthAttachmentFormat = rendering.stencilAttachmentFormat = formatsRT[5];
    VkGraphicsPipelineCreateInfo pipelineInfo{VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO, &rendering};
    pipelineInfo.flags = VK_PIPELINE_CREATE_DESCRIPTOR_BUFFER_BIT_EXT;
    pipelineInfo.layout = layout;
    pipelineInfo.stageCount = 2;
    pipelineInfo.pStages = stages;
    pipelineInfo.pVertexInputState = &vi;
    pipelineInfo.pInputAssemblyState = &ia;
    pipelineInfo.pViewportState = &viewport;
    pipelineInfo.pRasterizationState = &raster;
    pipelineInfo.pMultisampleState = &ms;
    pipelineInfo.pColorBlendState = &blend;
    pipelineInfo.pDynamicState = &dyn;
    pipelineInfo.pDepthStencilState = &depth;
    VkPipeline pipeline, prime = VK_NULL_HANDLE;
    VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipelineInfo, nullptr, &pipeline));
    if (mrt) {
        depth.depthWriteEnable = true;
        depth.depthCompareOp = VK_COMPARE_OP_GREATER_OR_EQUAL;
        VK(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &pipelineInfo, nullptr, &prime));
    }
    VkImage images[6];
    VkDeviceMemory memory[6];
    VkImageView views[6];
    VkImageMemoryBarrier initial[6]{};
    VkRenderingAttachmentInfo targets[6]{};
    for (u32 i = 0; i < total; i++) {
        bool z = i == 5;
        VkImageCreateInfo info{VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO};
        info.imageType = VK_IMAGE_TYPE_2D;
        info.format = formatsRT[i];
        info.extent = {W, H, 1};
        info.mipLevels = 1;
        info.arrayLayers = 1;
        info.samples = VK_SAMPLE_COUNT_1_BIT;
        info.usage = z ? VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT
                       : VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
        VK(vkCreateImage(device, &info, nullptr, &images[i]));
        VkMemoryRequirements req;
        vkGetImageMemoryRequirements(device, images[i], &req);
        memory[i] = allocate(req, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, false);
        VK(vkBindImageMemory(device, images[i], memory[i], 0));
        VkImageViewCreateInfo vi{VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO};
        vi.image = images[i];
        vi.viewType = VK_IMAGE_VIEW_TYPE_2D;
        vi.format = formatsRT[i];
        vi.subresourceRange = {
            VkImageAspectFlags(z ? VK_IMAGE_ASPECT_DEPTH_BIT | VK_IMAGE_ASPECT_STENCIL_BIT
                                 : VK_IMAGE_ASPECT_COLOR_BIT),
            0, 1, 0, 1};
        VK(vkCreateImageView(device, &vi, nullptr, &views[i]));
        auto &b = initial[i];
        b.sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER;
        b.srcQueueFamilyIndex = b.dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED;
        b.image = images[i];
        b.subresourceRange = vi.subresourceRange;
        b.newLayout =
            z ? VK_IMAGE_LAYOUT_DEPTH_STENCIL_ATTACHMENT_OPTIMAL : VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL;
        b.dstAccessMask =
            z ? VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_READ_BIT | VK_ACCESS_DEPTH_STENCIL_ATTACHMENT_WRITE_BIT
              : VK_ACCESS_COLOR_ATTACHMENT_READ_BIT | VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
        auto &target = targets[i];
        target.sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO;
        target.imageView = views[i];
        target.imageLayout = b.newLayout;
        target.storeOp = VK_ATTACHMENT_STORE_OP_STORE;
    }
    constexpr u32 offsetsRT[] = {0, 4, 12, 16, 18};
    u32 bytes = W * H * (mrt ? 22 : 4);
    Buffer readback(bytes, VK_BUFFER_USAGE_TRANSFER_DST_BIT);
    VkCommandPool pool;
    VkCommandPoolCreateInfo cp{VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    VK(vkCreateCommandPool(device, &cp, nullptr, &pool));
    VkQueryPool timestamps, statistics;
    VkQueryPoolCreateInfo qi{VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
    qi.queryType = VK_QUERY_TYPE_TIMESTAMP;
    qi.queryCount = 2;
    VK(vkCreateQueryPool(device, &qi, nullptr, &timestamps));
    qi.queryType = VK_QUERY_TYPE_PIPELINE_STATISTICS;
    qi.queryCount = 1;
    qi.pipelineStatistics = VK_QUERY_PIPELINE_STATISTIC_VERTEX_SHADER_INVOCATIONS_BIT |
                            VK_QUERY_PIPELINE_STATISTIC_FRAGMENT_SHADER_INVOCATIONS_BIT;
    VK(vkCreateQueryPool(device, &qi, nullptr, &statistics));
    VkCommandBuffer cmds[3];
    VkCommandBufferAllocateInfo ca{VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    ca.commandPool = pool;
    ca.commandBufferCount = mrt ? 3 : 2;
    ca.level = VK_COMMAND_BUFFER_LEVEL_PRIMARY;
    VK(vkAllocateCommandBuffers(device, &ca, cmds));
    VkRenderingInfo render{VK_STRUCTURE_TYPE_RENDERING_INFO};
    render.renderArea = area;
    render.layerCount = 1;
    render.colorAttachmentCount = colors;
    render.pColorAttachments = targets;
    if (mrt)
        render.pDepthAttachment = render.pStencilAttachment = targets + 5;
    for (u32 pass = 0; pass < ca.commandBufferCount; pass++) {
        bool verify = pass == 1, seed = pass == 2;
        VkCommandBuffer cmd = cmds[pass];
        VkCommandBufferBeginInfo bi{VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
        VK(vkBeginCommandBuffer(cmd, &bi));
        vkCmdResetQueryPool(cmd, timestamps, 0, 2);
        if (verify)
            vkCmdResetQueryPool(cmd, statistics, 0, 1);
        for (u32 j = 0; j < total; j++) {
            targets[j].loadOp = mrt && !seed && (!verify || j == 5) ? VK_ATTACHMENT_LOAD_OP_LOAD
                                                                    : VK_ATTACHMENT_LOAD_OP_CLEAR;
            auto &b = initial[j];
            b.oldLayout = seed || !mrt ? VK_IMAGE_LAYOUT_UNDEFINED : b.newLayout;
            b.srcAccessMask = seed || !mrt ? 0 : VK_ACCESS_MEMORY_WRITE_BIT;
        }
        vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0,
                             0, nullptr, 0, nullptr, total, initial);
        vkCmdBindPipeline(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, seed ? prime : pipeline);
        VkDescriptorBufferBindingInfoEXT bind{VK_STRUCTURE_TYPE_DESCRIPTOR_BUFFER_BINDING_INFO_EXT};
        bind.address = descriptors.address;
        bind.usage = VK_BUFFER_USAGE_RESOURCE_DESCRIPTOR_BUFFER_BIT_EXT;
        vkCmdBindDescriptorBuffersEXT(cmd, 1, &bind);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT, timestamps, 0);
        vkCmdBeginRendering(cmd, &render);
        if (verify)
            vkCmdBeginQuery(cmd, statistics, 0, 0);
        for (u32 job = 0; job < draws.size() * (seed ? 1 : loops); job++) {
            u32 i = job % draws.size();
            const auto &d = draws[i];
            VkBuffer buffers[streams];
            VkDeviceSize offsets[streams], ranges[streams], strides[streams];
            for (u32 j = 0; j < active; j++) {
                auto slice = slices[d.ids[1 + leaders[j]]];
                buffers[j] = data.buffer;
                offsets[j] = slice.offset;
                ranges[j] = slice.size;
                strides[j] = d.stride[leaders[j]];
            }
            vkCmdBindVertexBuffers2(cmd, 0, active, buffers, offsets, ranges, strides);
            vkCmdBindIndexBuffer(cmd, data.buffer, slices[d.ids[0]].offset,
                                 d.indexBytes == 2 ? VK_INDEX_TYPE_UINT16 : VK_INDEX_TYPE_UINT32);
            u32 zero = 0;
            VkDeviceSize offset = table * i;
            vkCmdSetDescriptorBufferOffsetsEXT(cmd, VK_PIPELINE_BIND_POINT_GRAPHICS, layout, 2, 1, &zero,
                                               &offset);
            vkCmdPushConstants(cmd, layout, VK_SHADER_STAGE_ALL_GRAPHICS, 0, sizeof(d.pc), d.pc);
            vkCmdDrawIndexed(cmd, d.count, d.instances, 0, int32_t(d.vertex), d.base);
        }
        if (verify)
            vkCmdEndQuery(cmd, statistics, 0);
        vkCmdEndRendering(cmd);
        vkCmdWriteTimestamp(cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, timestamps, 1);
        if (verify) {
            for (u32 j = 0; j < colors; j++) {
                auto barrier = initial[j];
                barrier.oldLayout = barrier.newLayout;
                barrier.newLayout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;
                barrier.srcAccessMask = VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT;
                barrier.dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
                vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,
                                     VK_PIPELINE_STAGE_TRANSFER_BIT, 0, 0, nullptr, 0, nullptr, 1,
                                     &barrier);
                VkBufferImageCopy copy{};
                copy.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1};
                copy.imageExtent = {W, H, 1};
                copy.bufferOffset = offsetsRT[j] * W * H;
                vkCmdCopyImageToBuffer(cmd, images[j], barrier.newLayout, readback.buffer, 1, &copy);
                std::swap(barrier.oldLayout, barrier.newLayout);
                barrier.srcAccessMask = VK_ACCESS_TRANSFER_READ_BIT;
                barrier.dstAccessMask = initial[j].dstAccessMask;
                vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT,
                                     VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, 0, 0, nullptr, 0,
                                     nullptr, 1, &barrier);
            }
            VkMemoryBarrier host{VK_STRUCTURE_TYPE_MEMORY_BARRIER};
            host.srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT;
            host.dstAccessMask = VK_ACCESS_HOST_READ_BIT;
            vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_HOST_BIT, 0, 1,
                                 &host, 0, nullptr, 0, nullptr);
        }
        VK(vkEndCommandBuffer(cmd));
    }
    if (mrt) {
        VkSubmitInfo seed{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        seed.commandBufferCount = 1;
        seed.pCommandBuffers = cmds + 2;
        VK(vkQueueSubmit(queue, 1, &seed, VK_NULL_HANDLE));
        VK(vkQueueWaitIdle(queue));
    }
    // Byte-wise hashing directly from uncached KGSL memory dominates short batches.
    std::vector<uint8_t> cached(bytes);
    u64 reference = 0;
    for (u32 i = 0; i < times + 2; i++) {
        bool verify = i == 0 || i == times + 1;
        VkSubmitInfo submit{VK_STRUCTURE_TYPE_SUBMIT_INFO};
        submit.commandBufferCount = 1;
        submit.pCommandBuffers = &cmds[verify];
        u64 start = boot();
        VK(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE));
        VK(vkQueueWaitIdle(queue));
        u64 end = boot(), ticks[2];
        VK(vkGetQueryPoolResults(device, timestamps, 0, 2, sizeof(ticks), ticks, 8,
                                 VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
        REQUIRE(ticks[1] > ticks[0]);
        if (verify) {
            u64 counters[2];
            VK(vkGetQueryPoolResults(device, statistics, 0, 1, sizeof(counters), counters, sizeof(counters),
                                     VK_QUERY_RESULT_64_BIT | VK_QUERY_RESULT_WAIT_BIT));
            memcpy(cached.data(), readback.ptr, bytes);
            u64 sum = 14695981039346656037ull;
            u32 pixels = 0;
            for (u32 k = 0; k < bytes; k++) {
                sum = (sum ^ cached[k]) * 1099511628211ull;
                pixels += k < W * H * 4 && k % 4 == 3 && cached[k];
            }
            printf("check %zu %llu %llu %u %016llx\n", draws.size() * loops,
                   (unsigned long long)counters[0], (unsigned long long)counters[1], pixels,
                   (unsigned long long)sum);
            fflush(stdout);
            REQUIRE(counters[0] && counters[1] && pixels && (!i || sum == reference));
            reference = sum;
        } else {
            printf("gpu %u %llu %llu %.0f\n", i, (unsigned long long)start, (unsigned long long)end,
                   double(ticks[1] - ticks[0]) * props.properties.limits.timestampPeriod);
        }
    }
    vkDestroyCommandPool(device, pool, nullptr);
    vkDestroyQueryPool(device, statistics, nullptr);
    vkDestroyQueryPool(device, timestamps, nullptr);
    for (u32 j = 0; j < total; j++) {
        vkDestroyImageView(device, views[j], nullptr);
        vkDestroyImage(device, images[j], nullptr);
        vkFreeMemory(device, memory[j], nullptr);
    }
    vkDestroyPipeline(device, prime, nullptr);
    vkDestroyPipeline(device, pipeline, nullptr);
    vkDestroyPipelineLayout(device, layout, nullptr);
    vkDestroyShaderModule(device, vs, nullptr);
    vkDestroyShaderModule(device, fs, nullptr);
    for (auto l : layouts)
        vkDestroyDescriptorSetLayout(device, l, nullptr);
    descriptors.release();
    data.release();
    readback.release();
    vkDestroyDevice(device, nullptr);
    vkDestroyInstance(instance, nullptr);
    return 0;
}

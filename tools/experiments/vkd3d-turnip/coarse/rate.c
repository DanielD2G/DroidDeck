#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
#include <vulkan/vulkan.h>
#define CK(x)                                                                                           \
    do {                                                                                                \
        VkResult status = (x);                                                                          \
        if (status) {                                                                                   \
            fprintf(stderr, "%s: %d\n", #x, status);                                                    \
            exit(2);                                                                                    \
        }                                                                                               \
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
        d, &(VkShaderModuleCreateInfo){ST(SHADER_MODULE_CREATE_INFO), .pCode = bytes, .codeSize = len},
        0, &s
    ));
    return s;
}
typedef struct {
    VkImage img;
    VkDeviceMemory mem;
    VkImageView view;
} Target;
static VkRenderingAttachmentInfo attachment(Target *target, VkFormat fmt, VkImageAspectFlags aspect) {
    VkImage img;
    VkDeviceMemory mem;
    VkImageView view;
    CK(vkCreateImage(
        d,
        &(VkImageCreateInfo){ST(IMAGE_CREATE_INFO), .imageType = VK_IMAGE_TYPE_2D, .format = fmt,
                             .extent = {64, 64, 1}, .mipLevels = 1, .arrayLayers = 1, .samples = 1,
                             .usage = aspect == VK_IMAGE_ASPECT_COLOR_BIT
                                          ? VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT
                                          : VK_IMAGE_USAGE_DEPTH_STENCIL_ATTACHMENT_BIT},
        0, &img
    ));
    VkMemoryRequirements req;
    vkGetImageMemoryRequirements(d, img, &req);
    CK(vkAllocateMemory(
        d,
        &(VkMemoryAllocateInfo){ST(MEMORY_ALLOCATE_INFO), .allocationSize = req.size,
                                .memoryTypeIndex = __builtin_ctz(req.memoryTypeBits)},
        0, &mem
    ));
    CK(vkBindImageMemory(d, img, mem, 0));
    CK(vkCreateImageView(
        d,
        &(VkImageViewCreateInfo){ST(IMAGE_VIEW_CREATE_INFO), .image = img,
                                 .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = fmt,
                                 .subresourceRange = {aspect, 0, 1, 0, 1}},
        0, &view
    ));
    *target = (Target){img, mem, view};
    return (VkRenderingAttachmentInfo){
        ST(RENDERING_ATTACHMENT_INFO),           .imageView = view,
        .imageLayout = VK_IMAGE_LAYOUT_GENERAL,  .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR,
        .storeOp = VK_ATTACHMENT_STORE_OP_STORE, .clearValue.depthStencil = {1.0f, 0}
    };
}
int main(void) {
    VkInstance ins;
    CK(vkCreateInstance(
        &(VkInstanceCreateInfo){ST(INSTANCE_CREATE_INFO),
                                .pApplicationInfo =
                                    &(VkApplicationInfo){ST(APPLICATION_INFO),
                                                         .apiVersion = VK_API_VERSION_1_3}},
        0, &ins
    ));
    VkPhysicalDevice p;
    uint32_t count = 1;
    CK(vkEnumeratePhysicalDevices(ins, &count, &p));
    if (!count)
        return 4;
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(p, &props);
    fprintf(stderr, "%s\n", props.deviceName);
    VkPhysicalDeviceFragmentShadingRateFeaturesKHR rate = {
        ST(PHYSICAL_DEVICE_FRAGMENT_SHADING_RATE_FEATURES_KHR), .pipelineFragmentShadingRate = 1
    };
    VkPhysicalDeviceDynamicRenderingFeatures render = {
        ST(PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES), .pNext = &rate, .dynamicRendering = 1
    };
    CK(vkCreateDevice(
        p,
        &(
            VkDeviceCreateInfo
        ){ST(DEVICE_CREATE_INFO), .pNext = &render, .queueCreateInfoCount = 1,
          .pQueueCreateInfos = &(VkDeviceQueueCreateInfo){ST(DEVICE_QUEUE_CREATE_INFO), .queueCount = 1,
                                                          .pQueuePriorities = (float[]){1}},
          .enabledExtensionCount = 1,
          .ppEnabledExtensionNames = (const char *[]){VK_KHR_FRAGMENT_SHADING_RATE_EXTENSION_NAME}},
        0, &d
    ));
    const VkFormat rgb = VK_FORMAT_R8G8B8A8_UNORM, depth = VK_FORMAT_D32_SFLOAT;
    Target targets[2];
    VkRenderingAttachmentInfo ca = attachment(&targets[0], rgb, VK_IMAGE_ASPECT_COLOR_BIT),
                              da = attachment(&targets[1], depth, VK_IMAGE_ASPECT_DEPTH_BIT);
    VkRect2D area = {{0, 0}, {64, 64}};
    VkRenderingInfo ri = {ST(RENDERING_INFO),        .renderArea = area,       .layerCount = 1,
                          .colorAttachmentCount = 1, .pColorAttachments = &ca, .pDepthAttachment = &da};
    VkPipelineLayout pl;
    CK(
        vkCreatePipelineLayout(d, &(VkPipelineLayoutCreateInfo){ST(PIPELINE_LAYOUT_CREATE_INFO)}, 0, &pl)
    );
    VkPipelineRenderingCreateInfo pci = {
        ST(PIPELINE_RENDERING_CREATE_INFO), .colorAttachmentCount = 1, .pColorAttachmentFormats = &rgb,
        .depthAttachmentFormat = depth
    };
    VkPipeline pipeline;
    VkShaderModule vs = shader("vert.spv"), fs = shader("frag.spv");
    VkDynamicState state = VK_DYNAMIC_STATE_FRAGMENT_SHADING_RATE_KHR;
    VkGraphicsPipelineCreateInfo gc = {
        ST(GRAPHICS_PIPELINE_CREATE_INFO),
        .pNext = &pci,
        .stageCount = 2,
        .pStages = (VkPipelineShaderStageCreateInfo[]){{ST(PIPELINE_SHADER_STAGE_CREATE_INFO),
                                                        .stage = VK_SHADER_STAGE_VERTEX_BIT,
                                                        .module = vs, .pName = "main"},
                                                       {ST(PIPELINE_SHADER_STAGE_CREATE_INFO),
                                                        .stage = VK_SHADER_STAGE_FRAGMENT_BIT,
                                                        .module = fs, .pName = "main"}},
        .pVertexInputState =
            &(VkPipelineVertexInputStateCreateInfo){ST(PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO)},
        .pInputAssemblyState =
            &(VkPipelineInputAssemblyStateCreateInfo){ST(PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO),
                                                      .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST},
        .pViewportState = &(
            VkPipelineViewportStateCreateInfo
        ){ST(PIPELINE_VIEWPORT_STATE_CREATE_INFO), .viewportCount = 1,
          .pViewports = &(VkViewport){0, 0, 64, 64, 0, 1}, .scissorCount = 1, .pScissors = &area},
        .pRasterizationState =
            &(VkPipelineRasterizationStateCreateInfo){ST(PIPELINE_RASTERIZATION_STATE_CREATE_INFO),
                                                      .lineWidth = 1},
        .pMultisampleState =
            &(VkPipelineMultisampleStateCreateInfo){ST(PIPELINE_MULTISAMPLE_STATE_CREATE_INFO),
                                                    .rasterizationSamples = 1},
        .pDepthStencilState =
            &(VkPipelineDepthStencilStateCreateInfo){ST(PIPELINE_DEPTH_STENCIL_STATE_CREATE_INFO),
                                                     .depthTestEnable = 1, .depthWriteEnable = 1,
                                                     .depthCompareOp = VK_COMPARE_OP_LESS},
        .pColorBlendState = &(
            VkPipelineColorBlendStateCreateInfo
        ){ST(PIPELINE_COLOR_BLEND_STATE_CREATE_INFO), .attachmentCount = 1,
          .pAttachments =
              &(VkPipelineColorBlendAttachmentState){.colorWriteMask = 15,
                                                     .blendEnable = getenv("BLEND") != NULL}},
        .pDynamicState =
            &(VkPipelineDynamicStateCreateInfo){ST(PIPELINE_DYNAMIC_STATE_CREATE_INFO),
                                                .dynamicStateCount = 1, .pDynamicStates = &state},
        .layout = pl
    };
    if (getenv("NODEPTH")) {
        ri.pDepthAttachment = NULL;
        pci.depthAttachmentFormat = VK_FORMAT_UNDEFINED;
        gc.pDepthStencilState = NULL;
    }
    CK(vkCreateGraphicsPipelines(d, 0, 1, &gc, 0, &pipeline));
    VkCommandPool pool;
    CK(vkCreateCommandPool(d, &(VkCommandPoolCreateInfo){ST(COMMAND_POOL_CREATE_INFO)}, 0, &pool));
    PFN_vkCmdSetFragmentShadingRateKHR set_rate =
        (PFN_vkCmdSetFragmentShadingRateKHR)vkGetDeviceProcAddr(d, "vkCmdSetFragmentShadingRateKHR");
    if (!set_rate)
        return 6;
    for (int i = 0; i < (getenv("WATCH") ? 3 : 1); i++) {
        if (i) {
            FILE *f = fopen("rate", "r+");
            if (!f || ftruncate(fileno(f), 0))
                return 5;
            if (i == 1)
                fputs("coarse_depth", f);
            fclose(f);
            usleep(100000);
        }
        fprintf(stderr, "pass %d\n", i);
        VkCommandBuffer cb;
        CK(vkAllocateCommandBuffers(
            d,
            &(VkCommandBufferAllocateInfo){ST(COMMAND_BUFFER_ALLOCATE_INFO), .commandPool = pool,
                                           .commandBufferCount = 1},
            &cb
        ));
        CK(vkBeginCommandBuffer(cb, &(VkCommandBufferBeginInfo){ST(COMMAND_BUFFER_BEGIN_INFO)}));
        vkCmdBeginRendering(cb, &ri);
        vkCmdBindPipeline(cb, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
        set_rate(
            cb, &(VkExtent2D){getenv("RATE") ? 2 : 1, 1}, (VkFragmentShadingRateCombinerOpKHR[]){0, 0}
        );
        vkCmdDraw(cb, 3, 1, 0, 0);
        vkCmdEndRendering(cb);
        CK(vkEndCommandBuffer(cb));
    }
    vkDestroyCommandPool(d, pool, 0);
    vkDestroyPipeline(d, pipeline, 0);
    vkDestroyPipelineLayout(d, pl, 0);
    vkDestroyShaderModule(d, vs, NULL);
    vkDestroyShaderModule(d, fs, NULL);
    for (unsigned i = 0; i < 2; i++) {
        vkDestroyImageView(d, targets[i].view, NULL);
        vkDestroyImage(d, targets[i].img, NULL);
        vkFreeMemory(d, targets[i].mem, NULL);
    }
    vkDestroyDevice(d, 0);
    vkDestroyInstance(ins, 0);
}

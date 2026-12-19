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
#include <string.h>
static VkPhysicalDevice gpu;
static VkDeviceMemory alloc(VkMemoryRequirements r, VkMemoryPropertyFlags flags) {
    VkPhysicalDeviceMemoryProperties p;
    vkGetPhysicalDeviceMemoryProperties(gpu, &p);
    for (unsigned i=0;i<p.memoryTypeCount;i++) {
        if ((r.memoryTypeBits & (1u<<i)) && (p.memoryTypes[i].propertyFlags & flags)==flags) {
            VkDeviceMemory mem;
            CK(vkAllocateMemory(d, &(VkMemoryAllocateInfo){ST(MEMORY_ALLOCATE_INFO),
                .allocationSize=r.size,.memoryTypeIndex=i},NULL,&mem));
            return mem;
        }
    }
    exit(6);
}
enum { INDEX=4096, TAG=INDEX+3072, INDIRECT=TAG+64, OUTPUT=INDIRECT+64, SIZE=OUTPUT+1024 };
typedef struct {uint32_t count, n, base; int off;} Draw;
static const Draw draws[]={
    {2304,5,3,7},{3,2,13,0},{768,1,6,2},{2304,16,2,5},
    {768,0,1,0},{2304,17,4,3},{768,4,0,9},{2304,5,9,4}
};
static uint32_t expected(const uint32_t *buf, unsigned x, unsigned row, unsigned c, int div) {
    Draw z=draws[row];
    if (x<z.base || x>=z.base+z.n) return 0;
    const uint32_t *a=buf+128*x+c;
    uint32_t u=a[4]*a[12]+a[20], v=a[32]*a[40]+a[48], w=a[56]*a[68]+a[88];
    uint32_t key[]={x,z.base,buf[TAG+(div ? x : z.base)],z.off};
    return ((u^v)+w)^key[c];
}
int main(int argc, char **argv) {
    if (argc!=3) return 3;
    int div=atoi(argv[1]), stats=!strcmp(argv[2],"stats");
    int run=stats || !strcmp(argv[2],"verify");
    if ((div!=1 && div!=0) || (!run && strcmp(argv[2],"compile"))) return 3;
    VkInstance instance;
    CK(vkCreateInstance(&(VkInstanceCreateInfo){ST(INSTANCE_CREATE_INFO),
       .pApplicationInfo=&(VkApplicationInfo){ST(APPLICATION_INFO),.apiVersion=VK_API_VERSION_1_3}},NULL,&instance));
    uint32_t count=1;
    CK(vkEnumeratePhysicalDevices(instance,&count,&gpu));
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(gpu,&props);
    printf("device=%s divisor=%d\n",props.deviceName,div);
    if (props.deviceType!=VK_PHYSICAL_DEVICE_TYPE_CPU && (props.vendorID!=0x5143 || props.deviceID!=0x44050a31)) return 3;
    VkPhysicalDeviceFeatures features;
    vkGetPhysicalDeviceFeatures(gpu,&features);
    if (stats && !features.pipelineStatisticsQuery) return 4;
    VkPhysicalDeviceVertexAttributeDivisorFeaturesEXT di={ST(PHYSICAL_DEVICE_VERTEX_ATTRIBUTE_DIVISOR_FEATURES_EXT),
        .vertexAttributeInstanceRateDivisor=1,.vertexAttributeInstanceRateZeroDivisor=1};
    VkPhysicalDeviceShaderDrawParametersFeatures dp={ST(PHYSICAL_DEVICE_SHADER_DRAW_PARAMETERS_FEATURES),
        .pNext=&di,.shaderDrawParameters=1};
    VkPhysicalDeviceDynamicRenderingFeatures render={ST(PHYSICAL_DEVICE_DYNAMIC_RENDERING_FEATURES),
        .pNext=&dp,.dynamicRendering=1};
    CK(vkCreateDevice(gpu,&(VkDeviceCreateInfo){ST(DEVICE_CREATE_INFO),.pNext=&render,
       .pEnabledFeatures=&(VkPhysicalDeviceFeatures){.drawIndirectFirstInstance=1,.pipelineStatisticsQuery=stats},
       .enabledExtensionCount=1,.ppEnabledExtensionNames=(const char*[]){VK_EXT_VERTEX_ATTRIBUTE_DIVISOR_EXTENSION_NAME},
       .queueCreateInfoCount=1,.pQueueCreateInfos=&(VkDeviceQueueCreateInfo){ST(DEVICE_QUEUE_CREATE_INFO),
       .queueCount=1,.pQueuePriorities=(float[]){1}}},NULL,&d));
    VkQueue queue;
    vkGetDeviceQueue(d,0,0,&queue);
    VkBuffer buf;
    CK(vkCreateBuffer(d,&(VkBufferCreateInfo){ST(BUFFER_CREATE_INFO),.size=SIZE*4,
        .usage=VK_BUFFER_USAGE_TRANSFER_DST_BIT|VK_BUFFER_USAGE_VERTEX_BUFFER_BIT|
            VK_BUFFER_USAGE_INDEX_BUFFER_BIT|VK_BUFFER_USAGE_STORAGE_BUFFER_BIT|VK_BUFFER_USAGE_INDIRECT_BUFFER_BIT},NULL,&buf));
    VkMemoryRequirements r;
    vkGetBufferMemoryRequirements(d,buf,&r);
    VkDeviceMemory mem=alloc(r,VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT|VK_MEMORY_PROPERTY_HOST_COHERENT_BIT);
    CK(vkBindBufferMemory(d,buf,mem,0));
    uint32_t *map;
    CK(vkMapMemory(d,mem,0,VK_WHOLE_SIZE,0,(void**)&map));
    for (unsigned i=0;i<SIZE;i++) map[i]=i*0x9e3779b9u^0xb315f461u;
    for (unsigned i=0;i<3072;i++) map[INDEX+i]=i%3;
    Draw z=draws[7];
    VkDrawIndexedIndirectCommand ind={z.count,z.n,3,z.off,z.base};
    memcpy(map+INDIRECT,&ind,sizeof ind);
    VkImage img;
    VkFormat fmt=VK_FORMAT_R32G32B32A32_UINT;
    CK(vkCreateImage(d,&(VkImageCreateInfo){ST(IMAGE_CREATE_INFO),.imageType=VK_IMAGE_TYPE_2D,
        .format=fmt,.extent={32,8,1},.mipLevels=1,.arrayLayers=1,.samples=1,
        .usage=VK_IMAGE_USAGE_TRANSFER_SRC_BIT|VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT},NULL,&img));
    vkGetImageMemoryRequirements(d,img,&r);
    VkDeviceMemory im=alloc(r,0);
    CK(vkBindImageMemory(d,img,im,0));
    VkImageSubresourceRange sr={VK_IMAGE_ASPECT_COLOR_BIT,0,1,0,1};
    VkImageView view;
    CK(vkCreateImageView(d,&(VkImageViewCreateInfo){ST(IMAGE_VIEW_CREATE_INFO),.image=img,
        .viewType=VK_IMAGE_VIEW_TYPE_2D,.format=fmt,.subresourceRange=sr},NULL,&view));
    VkDescriptorSetLayout sl;
    CK(vkCreateDescriptorSetLayout(d,&(VkDescriptorSetLayoutCreateInfo){ST(DESCRIPTOR_SET_LAYOUT_CREATE_INFO),
       .bindingCount=1,.pBindings=&(VkDescriptorSetLayoutBinding){0,VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,
        1,VK_SHADER_STAGE_VERTEX_BIT,NULL}},NULL,&sl));
    VkDescriptorPool pool;
    CK(vkCreateDescriptorPool(d,&(VkDescriptorPoolCreateInfo){ST(DESCRIPTOR_POOL_CREATE_INFO),
       .maxSets=1,.poolSizeCount=1,.pPoolSizes=&(VkDescriptorPoolSize){VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,1}},NULL,&pool));
    VkDescriptorSet set;
    CK(vkAllocateDescriptorSets(d,&(VkDescriptorSetAllocateInfo){ST(DESCRIPTOR_SET_ALLOCATE_INFO),
       .descriptorPool=pool,.descriptorSetCount=1,.pSetLayouts=&sl},&set));
    vkUpdateDescriptorSets(d,1,&(VkWriteDescriptorSet){ST(WRITE_DESCRIPTOR_SET),.dstSet=set,.descriptorCount=1,
       .descriptorType=VK_DESCRIPTOR_TYPE_STORAGE_BUFFER,.pBufferInfo=&(VkDescriptorBufferInfo){buf,0,INDEX*4}},0,NULL);
    VkPipelineLayout pl;
    CK(vkCreatePipelineLayout(d,&(VkPipelineLayoutCreateInfo){ST(PIPELINE_LAYOUT_CREATE_INFO),
       .setLayoutCount=1,.pSetLayouts=&sl,.pushConstantRangeCount=1,
       .pPushConstantRanges=&(VkPushConstantRange){VK_SHADER_STAGE_VERTEX_BIT,0,4}},NULL,&pl));
    VkShaderModule vs=shader("vert.spv"),fs=shader("frag.spv");
    VkPipelineRenderingCreateInfo pri={ST(PIPELINE_RENDERING_CREATE_INFO),.colorAttachmentCount=1,.pColorAttachmentFormats=&fmt};
    VkPipelineVertexInputDivisorStateCreateInfoEXT dv={ST(PIPELINE_VERTEX_INPUT_DIVISOR_STATE_CREATE_INFO_EXT),
        .vertexBindingDivisorCount=1,.pVertexBindingDivisors=&(VkVertexInputBindingDivisorDescriptionEXT){0,div}};
    VkRect2D area={{0,0},{32,8}};
    VkPipeline pipeline;
    VkGraphicsPipelineCreateInfo gc={ST(GRAPHICS_PIPELINE_CREATE_INFO),.pNext=&pri,.stageCount=2,
      .pStages=(VkPipelineShaderStageCreateInfo[]){
        {ST(PIPELINE_SHADER_STAGE_CREATE_INFO),.stage=VK_SHADER_STAGE_VERTEX_BIT,.module=vs,.pName="main"},
        {ST(PIPELINE_SHADER_STAGE_CREATE_INFO),.stage=VK_SHADER_STAGE_FRAGMENT_BIT,.module=fs,.pName="main"}},
      .pVertexInputState=&(VkPipelineVertexInputStateCreateInfo){ST(PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO),
        .pNext=&dv,.vertexBindingDescriptionCount=1,.pVertexBindingDescriptions=&(VkVertexInputBindingDescription){0,4,VK_VERTEX_INPUT_RATE_INSTANCE},
        .vertexAttributeDescriptionCount=1,.pVertexAttributeDescriptions=&(VkVertexInputAttributeDescription){0,0,VK_FORMAT_R32_UINT,0}},
      .pInputAssemblyState=&(VkPipelineInputAssemblyStateCreateInfo){ST(PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO),
           .topology=VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST},
      .pViewportState=&(VkPipelineViewportStateCreateInfo){ST(PIPELINE_VIEWPORT_STATE_CREATE_INFO),.viewportCount=1,
         .pViewports=&(VkViewport){0,0,32,8,0,1},.scissorCount=1,.pScissors=&area},
      .pRasterizationState=&(VkPipelineRasterizationStateCreateInfo){ST(PIPELINE_RASTERIZATION_STATE_CREATE_INFO),.lineWidth=1},
      .pMultisampleState=&(VkPipelineMultisampleStateCreateInfo){ST(PIPELINE_MULTISAMPLE_STATE_CREATE_INFO),.rasterizationSamples=1},
      .pColorBlendState=&(VkPipelineColorBlendStateCreateInfo){ST(PIPELINE_COLOR_BLEND_STATE_CREATE_INFO),.attachmentCount=1,
        .pAttachments=&(VkPipelineColorBlendAttachmentState){.colorWriteMask=15}},.layout=pl};
    CK(vkCreateGraphicsPipelines(d,0,1,&gc,NULL,&pipeline));
    VkCommandPool cp;
    CK(vkCreateCommandPool(d,&(VkCommandPoolCreateInfo){ST(COMMAND_POOL_CREATE_INFO)},NULL,&cp));
    VkCommandBuffer cmd;
    CK(vkAllocateCommandBuffers(d,&(VkCommandBufferAllocateInfo){ST(COMMAND_BUFFER_ALLOCATE_INFO),
       .commandPool=cp,.commandBufferCount=1},&cmd));
    CK(vkBeginCommandBuffer(cmd,&(VkCommandBufferBeginInfo){ST(COMMAND_BUFFER_BEGIN_INFO)}));
    VkQueryPool queries=VK_NULL_HANDLE;
    if (stats) {
        CK(vkCreateQueryPool(d,&(VkQueryPoolCreateInfo){ST(QUERY_POOL_CREATE_INFO),
           .queryType=VK_QUERY_TYPE_PIPELINE_STATISTICS,.queryCount=8,
           .pipelineStatistics=VK_QUERY_PIPELINE_STATISTIC_INPUT_ASSEMBLY_VERTICES_BIT |
              VK_QUERY_PIPELINE_STATISTIC_INPUT_ASSEMBLY_PRIMITIVES_BIT |
              VK_QUERY_PIPELINE_STATISTIC_VERTEX_SHADER_INVOCATIONS_BIT |
              VK_QUERY_PIPELINE_STATISTIC_FRAGMENT_SHADER_INVOCATIONS_BIT},NULL,&queries));
        vkCmdResetQueryPool(cmd,queries,0,8);
    }
    VkImageMemoryBarrier b={ST(IMAGE_MEMORY_BARRIER),.image=img,.subresourceRange=sr,
        .srcQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,.dstQueueFamilyIndex=VK_QUEUE_FAMILY_IGNORED,
        .newLayout=VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,.dstAccessMask=VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT};
    vkCmdPipelineBarrier(cmd,VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,
        0,0,NULL,0,NULL,1,&b);
    VkRenderingAttachmentInfo ra={ST(RENDERING_ATTACHMENT_INFO),.imageView=view,.imageLayout=b.newLayout,
       .loadOp=VK_ATTACHMENT_LOAD_OP_CLEAR,.storeOp=VK_ATTACHMENT_STORE_OP_STORE};
    vkCmdBeginRendering(cmd,&(VkRenderingInfo){ST(RENDERING_INFO),.layerCount=1,.renderArea=area,
        .colorAttachmentCount=1,.pColorAttachments=&ra});
    vkCmdBindPipeline(cmd,VK_PIPELINE_BIND_POINT_GRAPHICS,pipeline);
    vkCmdBindIndexBuffer(cmd,buf,INDEX*4,VK_INDEX_TYPE_UINT32);
    vkCmdBindVertexBuffers(cmd,0,1,&buf,(VkDeviceSize[]){TAG*4});
    vkCmdBindDescriptorSets(cmd,VK_PIPELINE_BIND_POINT_GRAPHICS,pl,0,1,&set,0,NULL);
    for (unsigned i=0;i<8;i++) {
        z=draws[i];
        vkCmdPushConstants(cmd,pl,VK_SHADER_STAGE_VERTEX_BIT,0,4,&i);
        if (stats) vkCmdBeginQuery(cmd,queries,i,0);
        if (i==7) vkCmdDrawIndexedIndirect(cmd,buf,INDIRECT*4,1,sizeof ind);
        else vkCmdDrawIndexed(cmd,z.count,z.n,3,z.off,z.base);
        if (stats) vkCmdEndQuery(cmd,queries,i);
    }
    vkCmdEndRendering(cmd);
    b.oldLayout=b.newLayout; b.srcAccessMask=b.dstAccessMask;
    b.newLayout=VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL; b.dstAccessMask=VK_ACCESS_TRANSFER_READ_BIT;
    vkCmdPipelineBarrier(cmd,VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,VK_PIPELINE_STAGE_TRANSFER_BIT,0,0,NULL,0,NULL,1,&b);
    vkCmdCopyImageToBuffer(cmd,img,b.newLayout,buf,1,&(VkBufferImageCopy){.bufferOffset=OUTPUT*4,
           .imageSubresource={VK_IMAGE_ASPECT_COLOR_BIT,0,0,1},.imageExtent={32,8,1}});
    vkCmdPipelineBarrier(cmd,VK_PIPELINE_STAGE_TRANSFER_BIT,VK_PIPELINE_STAGE_HOST_BIT,0,1,&(VkMemoryBarrier){
          ST(MEMORY_BARRIER),.srcAccessMask=VK_ACCESS_TRANSFER_WRITE_BIT,.dstAccessMask=VK_ACCESS_HOST_READ_BIT},0,NULL,0,NULL);
    CK(vkEndCommandBuffer(cmd));
    unsigned fail=0;
    if (run) {
        CK(vkQueueSubmit(queue,1,&(VkSubmitInfo){ST(SUBMIT_INFO),.commandBufferCount=1,.pCommandBuffers=&cmd},0));
        CK(vkQueueWaitIdle(queue));
        for (unsigned row=0;row<8;row++) for (unsigned x=0;x<32;x++) for (unsigned c=0;c<4;c++) {
            uint32_t a=map[OUTPUT+(32*row+x)*4+c],e=expected(map,x,row,c,div);
            if (a!=e && ++fail<5) fprintf(stderr,"row=%u x=%u channel=%u got=%x expected=%x\n",row,x,c,a,e);
        }
        printf("checked=1024 failed=%u\n",fail);
        if (stats) {
            uint64_t values[8][4];
            CK(vkGetQueryPoolResults(d,queries,0,8,sizeof values,values,sizeof values[0],
                VK_QUERY_RESULT_WAIT_BIT|VK_QUERY_RESULT_64_BIT));
            for (unsigned i=0;i<8;i++) {
                const uint64_t *v=values[i];
                uint64_t count=(uint64_t)draws[i].count*draws[i].n;
                printf("row=%u vertices=%llu primitives=%llu vs=%llu fs=%llu\n",i,
                    (unsigned long long)v[0],(unsigned long long)v[1],
                    (unsigned long long)v[2],(unsigned long long)v[3]);
                if (v[0]!=count || v[1]!=count/3 || !!v[2]!=!!count || !!v[3]!=!!count) fail++;
            }
            vkDestroyQueryPool(d,queries,NULL);
        }
    }
    vkDestroyCommandPool(d,cp,NULL);vkDestroyPipeline(d,pipeline,NULL);
    vkDestroyShaderModule(d,vs,NULL);vkDestroyShaderModule(d,fs,NULL);
    vkDestroyPipelineLayout(d,pl,NULL);vkDestroyDescriptorPool(d,pool,NULL);
    vkDestroyDescriptorSetLayout(d,sl,NULL);vkDestroyImageView(d,view,NULL);
    vkDestroyImage(d,img,NULL);vkFreeMemory(d,im,NULL);vkUnmapMemory(d,mem);
    vkDestroyBuffer(d,buf,NULL);vkFreeMemory(d,mem,NULL);vkDestroyDevice(d,NULL);vkDestroyInstance(instance,NULL);
    return !!fail;
}

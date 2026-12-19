#define _GNU_SOURCE
#include <fcntl.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vk_layer.h>
#include <vulkan/vulkan.h>

#define EXPORT __attribute__((visibility("default")))
#define SLOT_COUNT 6
#define UNIT (128u * 1024u)
#define CAPACITY (16u * 1024u * 1024u)
#define NEXT(d, fn) ((PFN_vk##fn)(d)->gdpa((d)->handle, "vk" #fn))
#define CHECK(call)                                                                                        \
    do {                                                                                                   \
        VkResult result = (call);                                                                          \
        if (result != VK_SUCCESS) {                                                                        \
            fprintf(d->log, "error,%s,%d\n", #call, result);                                               \
            return false;                                                                                  \
        }                                                                                                  \
    } while (0)

typedef struct Instance {
    void *key;
    VkInstance handle;
    PFN_vkGetInstanceProcAddr gipa;
    bool enable;
    struct Instance *next;
} Instance;

typedef struct {
    VkCommandBuffer cmd;
    VkFence fence;
    uint32_t mode;
    uint64_t frame, boot;
    bool pending, recorded;
} Slot;

typedef struct Device {
    void *key;
    VkDevice handle;
    PFN_vkGetDeviceProcAddr gdpa;
    PFN_vkSetDeviceLoaderData set_data;
    PFN_vkQueuePresentKHR present;
    VkQueue queues[16], selected;
    unsigned count;
    pthread_mutex_t lock;
    VkCommandPool pool;
    VkQueryPool queries;
    VkBuffer buffer;
    VkDeviceMemory memory;
    Slot slots[SLOT_COUNT];
    uint64_t frame;
    double period;
    uint64_t mask;
    uint32_t memory_types;
    int control;
    FILE *log;
    bool enabled, initialized;
    struct Device *next;
} Device;

static Instance *instances;
static Device *devices;
static pthread_mutex_t registry = PTHREAD_MUTEX_INITIALIZER;
static void *key(const void *obj) { return *(void *const *)obj; }
static Instance *instance_of(const void *obj) {
    pthread_mutex_lock(&registry);
    Instance *i = instances;
    while (i && i->key != key(obj))
        i = i->next;
    pthread_mutex_unlock(&registry);
    return i;
}
static Device *device_of(const void *obj) {
    pthread_mutex_lock(&registry);
    Device *d = devices;
    while (d && d->key != key(obj))
        d = d->next;
    pthread_mutex_unlock(&registry);
    return d;
}

static uint64_t now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_BOOTTIME, &ts);
    return (uint64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static bool prepare(Device *d) {
    VkCommandPoolCreateInfo pool = {VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO};
    pool.flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT;
    CHECK(NEXT(d, CreateCommandPool)(d->handle, &pool, NULL, &d->pool));
    VkQueryPoolCreateInfo timestamps = {VK_STRUCTURE_TYPE_QUERY_POOL_CREATE_INFO};
    timestamps.queryType = VK_QUERY_TYPE_TIMESTAMP;
    timestamps.queryCount = 2 * SLOT_COUNT;
    CHECK(NEXT(d, CreateQueryPool)(d->handle, &timestamps, NULL, &d->queries));
    VkBufferCreateInfo buffer = {VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO};
    buffer.size = CAPACITY;
    buffer.usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT;
    CHECK(NEXT(d, CreateBuffer)(d->handle, &buffer, NULL, &d->buffer));
    VkMemoryRequirements req;
    NEXT(d, GetBufferMemoryRequirements)(d->handle, d->buffer, &req);
    uint32_t bits = req.memoryTypeBits & d->memory_types;
    if (!bits)
        return false;
    VkMemoryAllocateInfo alloc = {VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO};
    alloc.allocationSize = req.size;
    alloc.memoryTypeIndex = __builtin_ctz(bits);
    CHECK(NEXT(d, AllocateMemory)(d->handle, &alloc, NULL, &d->memory));
    CHECK(NEXT(d, BindBufferMemory)(d->handle, d->buffer, d->memory, 0));
    VkCommandBufferAllocateInfo cb = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO};
    cb.commandPool = d->pool;
    cb.commandBufferCount = 1;
    VkFenceCreateInfo fence = {VK_STRUCTURE_TYPE_FENCE_CREATE_INFO};
    for (int i = 0; i < SLOT_COUNT; i++) {
        Slot *s = &d->slots[i];
        CHECK(NEXT(d, AllocateCommandBuffers)(d->handle, &cb, &s->cmd));
        CHECK(d->set_data(d->handle, s->cmd));
        CHECK(NEXT(d, CreateFence)(d->handle, &fence, NULL, &s->fence));
    }
    d->initialized = true;
    return true;
}

static bool collect(Device *d, unsigned idx) {
    Slot *s = &d->slots[idx];
    uint64_t ticks[2];
    CHECK(NEXT(d, GetQueryPoolResults)(d->handle, d->queries, 2 * idx, 2, sizeof(ticks), ticks, 8,
                                       VK_QUERY_RESULT_64_BIT));
    uint64_t delta = (ticks[1] - ticks[0]) & d->mask;
    fprintf(d->log, "gpu,%lu,%lu,%u,%.0f\n", s->frame, s->boot, s->mode, delta * d->period);
    s->pending = false;
    return true;
}

static bool record(Device *d, unsigned idx, uint32_t mode) {
    Slot *s = &d->slots[idx];
    if (s->recorded)
        CHECK(NEXT(d, ResetCommandBuffer)(s->cmd, 0));
    VkCommandBufferBeginInfo begin = {VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO};
    CHECK(NEXT(d, BeginCommandBuffer)(s->cmd, &begin));
    PFN_vkCmdPipelineBarrier barrier = NEXT(d, CmdPipelineBarrier);
    PFN_vkCmdWriteTimestamp stamp = NEXT(d, CmdWriteTimestamp);
    PFN_vkCmdFillBuffer fill = NEXT(d, CmdFillBuffer);
    const VkPipelineStageFlags all = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
    NEXT(d, CmdResetQueryPool)(s->cmd, d->queries, idx * 2, 2);
    barrier(s->cmd, all, all, 0, 0, NULL, 0, NULL, 0, NULL);
    stamp(s->cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, d->queries, idx * 2);
    barrier(s->cmd, all, all, 0, 0, NULL, 0, NULL, 0, NULL);
    for (uint32_t bytes = mode * UNIT; bytes;) {
        uint32_t n = bytes > CAPACITY ? CAPACITY : bytes;
        fill(s->cmd, d->buffer, 0, n, 0xa53a9751u ^ bytes);
        bytes -= n;
        if (bytes)
            barrier(s->cmd, all, all, 0, 0, NULL, 0, NULL, 0, NULL);
    }
    stamp(s->cmd, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, d->queries, idx * 2 + 1);
    barrier(s->cmd, all, all, 0, 0, NULL, 0, NULL, 0, NULL);
    CHECK(NEXT(d, EndCommandBuffer)(s->cmd));
    s->recorded = true;
    s->mode = mode;
    return true;
}

static bool inject(Device *d, VkQueue queue) {
    uint32_t mode;
    if (pread(d->control, &mode, sizeof(mode), 0) != sizeof(mode))
        return false;
    if (mode == UINT32_MAX)
        return true;
    if (mode == UINT32_MAX - 1) {
        fprintf(d->log, "bypass,%lu,%lu,%u,0\n", ++d->frame, now(), mode);
        return true;
    }
    if (mode > 768)
        return false;
    if (!d->initialized && !prepare(d))
        return false;
    unsigned idx = d->frame % SLOT_COUNT;
    Slot *s = &d->slots[idx];
    if (s->pending) {
        VkResult status = NEXT(d, GetFenceStatus)(d->handle, s->fence);
        if (status == VK_NOT_READY) {
            fprintf(d->log, "skip,%lu,%lu,%u,0\n", ++d->frame, now(), mode);
            return true;
        }
        if (status != VK_SUCCESS || !collect(d, idx))
            return false;
        CHECK(NEXT(d, ResetFences)(d->handle, 1, &s->fence));
    }
    if (!s->recorded || mode != s->mode) {
        if (!record(d, idx, mode))
            return false;
    }
    VkSubmitInfo submit = {VK_STRUCTURE_TYPE_SUBMIT_INFO};
    submit.commandBufferCount = 1;
    submit.pCommandBuffers = &s->cmd;
    s->boot = now();
    s->frame = ++d->frame;
    CHECK(NEXT(d, QueueSubmit)(queue, 1, &submit, s->fence));
    s->pending = true;
    return true;
}

static void probe(Device *d, VkQueue q) {
    pthread_mutex_lock(&d->lock);
    if (d->enabled) {
        if (!d->selected) {
            for (unsigned i = 0; i < d->count; i++)
                if (d->queues[i] == q)
                    d->selected = q;
        }
        if (d->selected == q && !inject(d, q)) {
            fprintf(d->log, "disabled\n");
            d->enabled = false;
        }
    }
    pthread_mutex_unlock(&d->lock);
}

static VkResult VKAPI_CALL present(VkQueue q, const VkPresentInfoKHR *info) {
    Device *d = device_of(q);
    if (!d || !d->present)
        return VK_ERROR_INITIALIZATION_FAILED;
    if (d->log && info->swapchainCount == 1)
        probe(d, q);
    return d->present(q, info);
}

static void VKAPI_CALL destroy_device(VkDevice dev, const VkAllocationCallbacks *allocator) {
    Device *d = device_of(dev);
    if (!d)
        return;
    if (d->log) {
        if (d->pool) {
            VkResult status = NEXT(d, DeviceWaitIdle)(dev);
            for (unsigned i = 0; i < SLOT_COUNT; i++) {
                if (d->slots[i].pending && status == VK_SUCCESS)
                    collect(d, i);
                if (d->slots[i].fence)
                    NEXT(d, DestroyFence)(dev, d->slots[i].fence, NULL);
            }
            NEXT(d, DestroyCommandPool)(dev, d->pool, NULL);
            if (d->queries)
                NEXT(d, DestroyQueryPool)(dev, d->queries, NULL);
            if (d->buffer)
                NEXT(d, DestroyBuffer)(dev, d->buffer, NULL);
            if (d->memory)
                NEXT(d, FreeMemory)(dev, d->memory, NULL);
        }
        fclose(d->log);
    }
    if (d->control >= 0)
        close(d->control);
    PFN_vkDestroyDevice destroy = NEXT(d, DestroyDevice);
    pthread_mutex_lock(&registry);
    Device **p = &devices;
    while (*p != d)
        p = &(*p)->next;
    *p = d->next;
    pthread_mutex_unlock(&registry);
    pthread_mutex_destroy(&d->lock);
    free(d);
    destroy(dev, allocator);
}

static VkResult VKAPI_CALL create_device(VkPhysicalDevice physical, const VkDeviceCreateInfo *info,
                                         const VkAllocationCallbacks *alloc, VkDevice *dev) {
    VkLayerDeviceCreateInfo *link = NULL;
    PFN_vkSetDeviceLoaderData set = NULL;
    for (VkLayerDeviceCreateInfo *p = (void *)info->pNext; p; p = (void *)p->pNext) {
        if (p->sType != VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO)
            continue;
        if (p->function == VK_LAYER_LINK_INFO)
            link = p;
        if (p->function == VK_LOADER_DATA_CALLBACK)
            set = p->u.pfnSetDeviceLoaderData;
    }
    if (!link || !link->u.pLayerInfo)
        return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr gipa = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    PFN_vkGetDeviceProcAddr gdpa = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
    link->u.pLayerInfo = link->u.pLayerInfo->pNext;
    Instance *i = instance_of(physical);
    PFN_vkCreateDevice create = (PFN_vkCreateDevice)gipa(i ? i->handle : NULL, "vkCreateDevice");
    if (!create)
        return VK_ERROR_INITIALIZATION_FAILED;
    Device *d = calloc(1, sizeof(*d));
    if (!d)
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    VkResult result = create(physical, info, alloc, dev);
    if (result != VK_SUCCESS) {
        free(d);
        return result;
    }
    d->handle = *dev;
    d->key = key(*dev);
    d->gdpa = gdpa;
    d->set_data = set;
    d->present = NEXT(d, QueuePresentKHR);
    d->control = -1;
    pthread_mutex_init(&d->lock, NULL);
    const char *dir = getenv("DD_CALIBRATION_DIR");
    if (i && i->enable && set && dir && dir[0] == '/') {
        VkPhysicalDeviceProperties props;
        ((PFN_vkGetPhysicalDeviceProperties)gipa(i->handle, "vkGetPhysicalDeviceProperties"))(physical,
                                                                                              &props);
        VkPhysicalDeviceMemoryProperties types;
        ((PFN_vkGetPhysicalDeviceMemoryProperties)gipa(i->handle, "vkGetPhysicalDeviceMemoryProperties"))(
            physical, &types);
        for (unsigned j = 0; j < types.memoryTypeCount; j++)
            if (types.memoryTypes[j].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)
                d->memory_types |= 1u << j;
        uint32_t n = 1;
        VkQueueFamilyProperties family = {0};
        ((PFN_vkGetPhysicalDeviceQueueFamilyProperties)gipa(
            i->handle, "vkGetPhysicalDeviceQueueFamilyProperties"))(physical, &n, &family);
        for (unsigned j = 0; j < info->queueCreateInfoCount; j++) {
            const VkDeviceQueueCreateInfo *q = &info->pQueueCreateInfos[j];
            if (q->queueFamilyIndex || q->flags)
                continue;
            for (unsigned k = 0; k < q->queueCount && d->count < 16; k++)
                NEXT(d, GetDeviceQueue)(*dev, 0, k, &d->queues[d->count++]);
        }
        d->period = props.limits.timestampPeriod;
        int folder = open(dir, O_DIRECTORY | O_CLOEXEC | O_RDONLY | O_NOFOLLOW);
        if (folder >= 0 && n && family.timestampValidBits >= 36 && family.timestampValidBits <= 64 &&
            (family.queueFlags & VK_QUEUE_GRAPHICS_BIT) && d->count && d->period > 0) {
            d->mask = UINT64_MAX >> (64 - family.timestampValidBits);
            d->control = openat(folder, "control", O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
            if (d->control >= 0) {
                char name[96];
                snprintf(name, sizeof(name), "queue-%d-%lu.csv", getpid(), now());
                int fd = openat(folder, name, O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0600);
                if (fd >= 0) {
                    d->log = fdopen(fd, "w");
                    if (d->log) {
                        setvbuf(d->log, NULL, _IOLBF, 0);
                        fprintf(d->log, "start,%d,%lu,%u,%.6f\n", getpid(), now(), d->count, d->period);
                        d->enabled = true;
                    } else
                        close(fd);
                }
            }
        }
        if (folder >= 0)
            close(folder);
    }
    pthread_mutex_lock(&registry);
    d->next = devices;
    devices = d;
    pthread_mutex_unlock(&registry);
    return result;
}

static VkResult VKAPI_CALL create_instance(const VkInstanceCreateInfo *info,
                                           const VkAllocationCallbacks *alloc, VkInstance *inst) {
    VkLayerInstanceCreateInfo *chain = (void *)info->pNext;
    while (chain && !(chain->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO &&
                      chain->function == VK_LAYER_LINK_INFO))
        chain = (void *)chain->pNext;
    if (!chain || !chain->u.pLayerInfo)
        return VK_ERROR_INITIALIZATION_FAILED;
    PFN_vkGetInstanceProcAddr next = chain->u.pLayerInfo->pfnNextGetInstanceProcAddr;
    chain->u.pLayerInfo = chain->u.pLayerInfo->pNext;
    PFN_vkCreateInstance create = (PFN_vkCreateInstance)next(NULL, "vkCreateInstance");
    if (!create)
        return VK_ERROR_INITIALIZATION_FAILED;
    Instance *i = calloc(1, sizeof(*i));
    if (!i)
        return VK_ERROR_OUT_OF_HOST_MEMORY;
    VkResult result = create(info, alloc, inst);
    if (result != VK_SUCCESS) {
        free(i);
        return result;
    }
    const char *engine = info->pApplicationInfo ? info->pApplicationInfo->pEngineName : NULL;
    i->enable = engine && !strcmp(engine, "vkd3d");
    i->handle = *inst;
    i->key = key(*inst);
    i->gipa = next;
    pthread_mutex_lock(&registry);
    i->next = instances;
    instances = i;
    pthread_mutex_unlock(&registry);
    return result;
}

static void VKAPI_CALL destroy_instance(VkInstance instance, const VkAllocationCallbacks *alloc) {
    Instance *i = instance_of(instance);
    if (!i)
        return;
    PFN_vkDestroyInstance destroy = (PFN_vkDestroyInstance)i->gipa(instance, "vkDestroyInstance");
    pthread_mutex_lock(&registry);
    Instance **p = &instances;
    while (*p != i)
        p = &(*p)->next;
    *p = i->next;
    pthread_mutex_unlock(&registry);
    free(i);
    destroy(instance, alloc);
}

static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice dev, const char *name) {
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (PFN_vkVoidFunction)device_proc;
    Device *d = dev ? device_of(dev) : NULL;
    if (!d)
        return NULL;
    if (!strcmp(name, "vkDestroyDevice"))
        return (PFN_vkVoidFunction)destroy_device;
    if (!strcmp(name, "vkQueuePresentKHR") && d->present)
        return (PFN_vkVoidFunction)present;
    return d->gdpa(dev, name);
}

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance inst, const char *name) {
    if (!strcmp(name, "vkGetInstanceProcAddr"))
        return (PFN_vkVoidFunction)instance_proc;
    if (!strcmp(name, "vkGetDeviceProcAddr"))
        return (PFN_vkVoidFunction)device_proc;
    if (!strcmp(name, "vkCreateInstance"))
        return (PFN_vkVoidFunction)create_instance;
    if (!strcmp(name, "vkDestroyInstance"))
        return (PFN_vkVoidFunction)destroy_instance;
    if (!strcmp(name, "vkCreateDevice"))
        return (PFN_vkVoidFunction)create_device;
    if (!strcmp(name, "vkDestroyDevice"))
        return (PFN_vkVoidFunction)destroy_device;
    Instance *i = inst ? instance_of(inst) : NULL;
    if (!i)
        return NULL;
    PFN_vkVoidFunction next = i->gipa(inst, name);
    if (next && !strcmp(name, "vkQueuePresentKHR"))
        return (PFN_vkVoidFunction)present;
    return next;
}

EXPORT VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(VkNegotiateLayerInterface *v) {
    if (!v || v->loaderLayerInterfaceVersion < 2)
        return VK_ERROR_INITIALIZATION_FAILED;
    v->loaderLayerInterfaceVersion = 2;
    v->pfnGetInstanceProcAddr = instance_proc;
    v->pfnGetDeviceProcAddr = device_proc;
    v->pfnGetPhysicalDeviceProcAddr = NULL;
    return VK_SUCCESS;
}

EXPORT int dd_calibration_smoke(PFN_vkGetInstanceProcAddr get, unsigned count) {
    VkApplicationInfo app = {VK_STRUCTURE_TYPE_APPLICATION_INFO};
    app.apiVersion = VK_API_VERSION_1_2;
    app.pEngineName = "vkd3d";
    VkInstanceCreateInfo info = {VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    info.pApplicationInfo = &app;
    VkInstance inst;
    if (((PFN_vkCreateInstance)get(NULL, "vkCreateInstance"))(&info, NULL, &inst) != VK_SUCCESS)
        return 1;
    uint32_t n = 1;
    VkPhysicalDevice gpu;
    if (((PFN_vkEnumeratePhysicalDevices)get(inst, "vkEnumeratePhysicalDevices"))(inst, &n, &gpu) !=
            VK_SUCCESS ||
        !n)
        return 2;
    VkDeviceQueueCreateInfo q = {VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO};
    float priority = 1;
    q.queueCount = 1;
    q.pQueuePriorities = &priority;
    VkDeviceCreateInfo dc = {VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO};
    dc.queueCreateInfoCount = 1;
    dc.pQueueCreateInfos = &q;
    VkDevice dev;
    if (((PFN_vkCreateDevice)get(inst, "vkCreateDevice"))(gpu, &dc, NULL, &dev) != VK_SUCCESS)
        return 3;
    Device *d = device_of(dev);
    if (!d || !d->enabled || !d->count)
        return 4;
    VkQueue queue;
    ((PFN_vkGetDeviceQueue)get(inst, "vkGetDeviceQueue"))(dev, 0, 0, &queue);
    for (unsigned j = 0; j < count; j++) {
        probe(d, queue);
        if (!d->enabled || NEXT(d, QueueWaitIdle)(queue) != VK_SUCCESS)
            return 5;
    }
    ((PFN_vkDestroyDevice)get(inst, "vkDestroyDevice"))(dev, NULL);
    ((PFN_vkDestroyInstance)get(inst, "vkDestroyInstance"))(inst, NULL);
    return 0;
}

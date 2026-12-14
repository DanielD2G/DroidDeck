#include <vulkan/vulkan.h>
#include <algorithm>
#include <cassert>
#include <cstdint>
#include <unistd.h>

struct AHardwareBuffer { uint64_t usage; };
using AHardwareBuffer_Desc = AHardwareBuffer;
void AHardwareBuffer_describe(AHardwareBuffer *b, AHardwareBuffer_Desc *d) { *d = *b; }
struct Image {
    VkImage handle{};
    VkImageView view{};
    AHardwareBuffer *buffer{};
    bool storage{};
    void release(int) { *this = {}; }
};

static unsigned copies, stores, allocations, releases, attempts;
static VkImageView bound;
static bool refuse;
static constexpr auto general = VK_IMAGE_LAYOUT_GENERAL;
static constexpr auto rgba = VK_FORMAT_R8G8B8A8_UNORM;
void vkCmdCopyImage(VkCommandBuffer, VkImage, VkImageLayout, VkImage, VkImageLayout, unsigned, VkImageCopy *) { ++copies; }
static void vkUpdateDescriptorSets(int, unsigned n, VkWriteDescriptorSet *writes, int, void *) {
    bound = nullptr;
    for (unsigned i = 0; i < n; ++i)
        if (writes[i].dstBinding == 4) bound = writes[i].pImageInfo->imageView;
}
#define CHECK(x) do { assert((x) == VK_SUCCESS); } while (0)
#define SUCCESS(name) template<class... Args> VkResult name(Args...) { return VK_SUCCESS; }

struct Recorder {
    static constexpr unsigned bindingCount = 12;
    uint64_t storageUsage = 3;
    uint32_t cursor{}, width = 1920, height = 1080, lw = 960, lh = 544;
    bool history{}, routeLogged{}, pending{};
    Image cache[8], snapshot[2], gray[2], flow[2], output, cutMask, motion;
    int dev{}, queue{}, fence{}, luma{}, resolve{}, cut{}, interpolate{}, sessions[2]{};
    unsigned family = 2;
    VkDescriptorSet set{};
    VkSampler sampler{};
    VkCommandBuffer cmd{}, snapshotCmd{};
    VkSemaphore producer{}, original{}, midpoint{};

    SUCCESS(bind) SUCCESS(importFd) SUCCESS(vkBeginCommandBuffer) SUCCESS(vkEndCommandBuffer)
    SUCCESS(vkResetCommandBuffer) SUCCESS(vkResetFences) SUCCESS(vkQueueSubmit)
    void execute(...) {}
    void dispatch(...) {}
    void droiddeck_log(...) {}
    bool exportSync(VkSemaphore, int *) { return true; }

    bool image(Image &i, uint32_t, uint32_t, VkFormat, AHardwareBuffer *b = nullptr, bool storage = false) {
        if (storage) {
            attempts++;
            if (refuse) return false;
        }
        if (!b) allocations++;
        i = {reinterpret_cast<VkImage>(&i), reinterpret_cast<VkImageView>(&i), b, storage};
        return true;
    }
    void barrier(Image &i, VkImageLayout, VkAccessFlags src, VkAccessFlags dst,
                 unsigned from = VK_QUEUE_FAMILY_IGNORED, unsigned to = VK_QUEUE_FAMILY_IGNORED) {
        if (!i.buffer || src == VK_ACCESS_TRANSFER_READ_BIT || dst == VK_ACCESS_TRANSFER_READ_BIT) return;
        const auto write = i.storage ? VK_ACCESS_SHADER_WRITE_BIT : VK_ACCESS_TRANSFER_WRITE_BIT;
        if (dst) {
            assert(from == VK_QUEUE_FAMILY_FOREIGN_EXT && to == family && dst == write);
            if (i.storage) stores++;
        } else {
            assert(from == family && to == VK_QUEUE_FAMILY_FOREIGN_EXT && src == write);
            releases++;
        }
    }
    // ENGINE
};

int main() {
    AHardwareBuffer real{3}, direct{3}, fallback{1}, rejected{3};
    Recorder r;
    int ready = -1, extra = -1;
    assert(r.run(&real, &direct, &ready, &extra));
    assert(!bound && !allocations && copies == 1 && !releases);
    assert(r.run(&real, &direct, &ready, &extra));
    assert(bound == r.cache[1].view && !allocations && copies == 2 && stores == 1 && releases == 1);
    assert(r.run(&real, &fallback, &ready, &extra));
    assert(bound == r.output.view && allocations == 1 && copies == 4 && attempts == 1 && releases == 2);
    refuse = true;
    assert(r.run(&real, &rejected, &ready, &extra));
    assert(bound == r.output.view && allocations == 1 && copies == 6 && attempts == 2 && releases == 3);
    assert(r.run(&real, &direct, &ready, &extra));
    assert(bound == r.cache[1].view && copies == 7 && stores == 2 && releases == 4);
}

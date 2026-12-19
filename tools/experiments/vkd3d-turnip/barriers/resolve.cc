#include "tu_cmd_buffer.h"
#include "tu_knl.h"
#include "common/freedreno_pm4.h"

extern "C" void inspect_resolves(VkCommandBuffer handle);
extern "C" void inspect_resolves(VkCommandBuffer handle)
{
    const auto *cs = &tu_cmd_buffer_from_handle(handle)->cs;
    unsigned count[128] = {}, events[256] = {};
    for (unsigned i = 0; i < cs->entry_count; ++i) {
        const auto &ib = cs->entries[i];
        const auto *p = static_cast<const uint32_t *>(ib.bo->map) + ib.offset / 4;
        const auto *end = p + ib.size / 4;
        while (p < end) {
            uint32_t header = *p++;
            unsigned words;
            if (pkt_is_type7(header)) {
                unsigned op = cp_type7_opcode(header);
                ++count[op];
                words = type7_pkt_size(header);
                if (op == CP_EVENT_WRITE7 && words && p < end)
                    ++events[*p & 255];
            } else if (pkt_is_type4(header)) {
                words = type4_pkt_size(header);
            } else {
                abort();
            }
            if (words > unsigned(end - p))
                abort();
            p += words;
        }
    }
    printf("color=%u depth=%u invalidate=%u idle=%u blit=%u ib=%u\n",
           events[CCU_CLEAN_COLOR], events[CCU_CLEAN_DEPTH], events[CACHE_INVALIDATE7],
           count[CP_WAIT_FOR_IDLE], count[CP_BLIT], count[CP_INDIRECT_BUFFER]);
}

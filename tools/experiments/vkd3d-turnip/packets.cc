#include "tu_cmd_buffer.h"
#include "tu_knl.h"
#include "tu_buffer.h"
#include "common/freedreno_pm4.h"

extern "C" void inspect_packets(VkCommandBuffer handle, VkBuffer buffer, VkDeviceSize offset);
extern "C" void inspect_packets(VkCommandBuffer handle, VkBuffer buffer, VkDeviceSize offset)
{
    const struct tu_cs *cs = &tu_cmd_buffer_from_handle(handle)->cs;
    unsigned count[128] = {};
    unsigned grids = 0, wge = 0, dwords = 0;
    const auto expected = vk_buffer_address(&tu_buffer_from_handle(buffer)->vk, offset);
    for (unsigned i = 0; i < cs->entry_count; ++i) {
        const auto &ib = cs->entries[i];
        const auto *p = static_cast<const uint32_t *>(ib.bo->map) + ib.offset / 4;
        const auto *end = p + ib.size / 4;
        while (p < end) {
            uint32_t header = *p++;
            unsigned words;
            if (pkt_is_type7(header)) {
                ++count[cp_type7_opcode(header)];
                words = type7_pkt_size(header);
            } else if (pkt_is_type4(header)) {
                words = type4_pkt_size(header);
                grids += type4_pkt_offset(header) == REG_A7XX_SP_CS_NDRANGE_0;
                wge += type4_pkt_offset(header) == REG_A7XX_SP_CS_WGE_CNTL;
            } else {
                abort();
            }
            if (words > unsigned(end - p))
                abort();
            if (pkt_is_type7(header) && cp_type7_opcode(header) == CP_EXEC_CS_INDIRECT) {
                if (words != 4 || (uint64_t(p[2]) << 32 | p[1]) != expected)
                    abort();
            }
            dwords += words + 1;
            p += words;
        }
    }
    if (getenv("DD_GRID"))
        printf("grids=%u\nwge=%u\ndwords=%u\n", grids, wge, dwords);
    printf("idle=%u\ncopy=%u\nib=%u\ndirect=%u\nindirect=%u\n",
           count[CP_WAIT_FOR_IDLE], count[CP_MEM_TO_MEM], count[CP_INDIRECT_BUFFER],
           count[CP_EXEC_CS], count[CP_EXEC_CS_INDIRECT]);
}

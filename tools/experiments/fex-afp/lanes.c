#include <asm/hwcap.h>
#include <inttypes.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/auxv.h>

#ifndef HWCAP2_AFP
#define HWCAP2_AFP (1UL << 20)
#endif

typedef uint32_t quad __attribute__((vector_size(16)));

#define TRY(op, form, width) do {                                         \
    quad out = second;                                                    \
    __asm__ volatile(#op " %" #form "0,%" #form "1,%" #form "0"          \
                     : "+w"(out) : "w"(first));                           \
    for (unsigned i = width; i < 4; ++i) {                                \
        if (out[i] != first[i]) {                                         \
            fprintf(stderr, #op "." #form " lane %u = %08x\n", i, out[i]); \
            failed = 1;                                                   \
        }                                                                 \
    }                                                                     \
} while (0)
#define PAIR(op) do { TRY(op, s, 1); TRY(op, d, 2); } while (0)

int main(void) {
    if (!(getauxval(AT_HWCAP2) & HWCAP2_AFP)) return 2;
    const quad first = {0x3f800000, 0x3ff00000, 1, 1};
    const quad second = {0x40000000, 0x40000000, 2, 2};
    const uint64_t ah = 1u << 1, nep = 1u << 2;
    uint64_t fpcr, hz;
    int failed = 0;
    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(hz));
    __asm__ volatile("mrs %0, fpcr" : "=r"(fpcr));
    __asm__ volatile("msr fpcr,%0" :: "r"(fpcr | ah | nep));
    PAIR(fadd);
    PAIR(fsub);
    PAIR(fmul);
    PAIR(fdiv);
    PAIR(fmin);
    PAIR(fmax);
    __asm__ volatile("msr fpcr,%0" :: "r"(fpcr));
    printf("AFP merge %s, CNTFRQ_EL0=%" PRIu64 " Hz\n", failed ? "failed" : "ok", hz);
    return failed;
}

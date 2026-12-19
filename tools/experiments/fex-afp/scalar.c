#include <windows.h>
#include <stdint.h>
#include <stdio.h>

typedef uint32_t lanes __attribute__((vector_size(32)));
static uint64_t digest = 14695981039346656037ull;
static unsigned count;

static void check(lanes dst, lanes ref, lanes first, unsigned width) {
    for (unsigned i = 0; i < 8; i++) {
        if (dst[i] != ref[i] || (i >= width && dst[i] != (i < 4 ? first[i] : 0))) {
            fprintf(stderr, "case %u lane %u got %08x ref %08x first %08x\n",
                    count, i, dst[i], ref[i], first[i]);
            ExitProcess(2);
        }
        digest = (digest ^ dst[i]) * 1099511628211ull;
    }
    ++count;
}

#define VERIFY(op, width) do { \
    lanes dst = b, ref = a; \
    __asm__ volatile(op " %x0,%x1,%x0" : "+x"(dst) : "x"(a)); \
    __asm__ volatile(op " %x1,%x0,%x0" : "+x"(ref) : "x"(b)); \
    check(dst, ref, a, width); \
} while (0)
#define PAIR(op) VERIFY("v" #op "ss", 1); VERIFY("v" #op "sd", 2)

static uint32_t state = 0x5e1a17;
static uint32_t next(void) {
    state ^= state << 13;
    state ^= state >> 17;
    state ^= state << 5;
    return state;
}

static void verify(void) {
    const uint64_t edge[] = {0, 0x8000000080000000ull, 1, 0x7ff000007f800000ull,
        0xfff00000ff800000ull, 0x7ff800017fc00001ull, 0x7ff000017f800001ull, 0x3ff000003f800000ull};
    for (unsigned n = 0; n < 8192; n++) {
        lanes a, b;
        for (unsigned i = 0; i < 8; i++) {
            a[i] = next();
            b[i] = next();
        }
        if (n < 64) {
            a[0] = edge[n / 8]; a[1] = edge[n / 8] >> 32;
            b[0] = edge[n % 8]; b[1] = edge[n % 8] >> 32;
        }
        PAIR(add); PAIR(sub); PAIR(mul); PAIR(div); PAIR(min); PAIR(max);
    }
    printf("verified %u digest %016llx\n", count, (unsigned long long)digest);
}

#define MACRO4(op) \
    op " %%xmm0,%%xmm4,%%xmm0\n" op " %%xmm1,%%xmm5,%%xmm1\n" \
    op " %%xmm2,%%xmm6,%%xmm2\n" op " %%xmm3,%%xmm7,%%xmm3\n"
static double bench(void) {
    LARGE_INTEGER freq, before, after;
    unsigned rounds = 500000;
    const uint32_t init = 0x3f800000;
    if (!QueryPerformanceFrequency(&freq) || !QueryPerformanceCounter(&before)) ExitProcess(3);
    __asm__ volatile(
        "vmovd %1,%%xmm4\n vmovaps %%xmm4,%%xmm5\n vmovaps %%xmm4,%%xmm6\n vmovaps %%xmm4,%%xmm7\n"
        "vxorps %%xmm0,%%xmm0,%%xmm0\n vxorps %%xmm1,%%xmm1,%%xmm1\n"
        "vxorps %%xmm2,%%xmm2,%%xmm2\n vxorps %%xmm3,%%xmm3,%%xmm3\n"
        "1:\n .rept 4\n" MACRO4("vaddss") MACRO4("vmulss")
        " .endr\n sub $1,%0\n jnz 1b\n"
        : "+r"(rounds) : "r"(init) : "cc","xmm0","xmm1","xmm2","xmm3","xmm4","xmm5","xmm6","xmm7");
    if (!QueryPerformanceCounter(&after)) ExitProcess(4);
    return (after.QuadPart - before.QuadPart) * 1e9 / freq.QuadPart / 16000000;
}

int main(void) {
    verify();
    bench();
    for (int i = 0; i < 9; ++i) printf("%.4f ", bench());
    puts("OK");
    return 0;
}

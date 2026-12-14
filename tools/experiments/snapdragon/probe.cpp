#include "snapdragon_fg.h"
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdarg>
#include <cstdio>
#include <ctime>
#include <poll.h>
#include <unistd.h>

extern "C" void droiddeck_log(const char *, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vprintf(fmt, ap);
    va_end(ap);
    puts("");
}

static double ms() {
    timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1000.0 + t.tv_nsec / 1e6;
}

constexpr int w = 1920, h = 1080;

static bool fine;

static int pattern(int x, int y) {
    return (int)((unsigned)(x / 12 * 9863 + y / 16 * 4349 + (fine ? x * y / 16 : (x / 8) * (y / 6))) % 256);
}

static void fill(AHardwareBuffer *buf, int offset, bool flat) {
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(buf, &desc);
    void *data;
    assert(AHardwareBuffer_lock(buf, AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN, -1, nullptr, &data) == 0);
    for (int y = 0; y < h; ++y) {
        for (int x = 0; x < w; ++x) {
            unsigned c = pattern(x - offset, y);
            ((uint32_t *)data)[y * desc.stride + x] = flat ? 0xffab774d : 0xff000000 | c * 0x010101;
        }
    }
    assert(!AHardwareBuffer_unlock(buf, nullptr));
}

static int measure(AHardwareBuffer *buf, bool flat) {
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(buf, &desc);
    void *data;
    assert(!AHardwareBuffer_lock(buf, AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN, -1, nullptr, &data));
    int best = -1;
    double error = 256, real = 0;
    for (int offset = 0; offset <= 32; offset++) {
        double sum = 0;
        int count = 0;
        for (int y = 80; y < h - 80; y += 7) {
            for (int x = 80; x < w - 80; x += 3) {
                unsigned color = ((uint32_t *)data)[y * desc.stride + x];
                if (flat) assert(color == 0xffab774d);
                sum += std::abs((int)(color & 255) - pattern(x - offset, y));
                count++;
            }
        }
        if (offset == 16) real = sum / count;
        if (sum / count < error) { error = sum / count; best = offset; }
    }
    assert(!AHardwareBuffer_unlock(buf, nullptr));
    if (!flat) assert(error < 16 && error < real / 2);
    if (!flat) printf("translation=%d px (expected 8), MAE=%.2f, MAE vs repeat=%.2f\n", best, error, real);
    return best;
}

static void waitFor(int fd) {
    if (fd < 0) return;
    pollfd p{fd, POLLIN, 0};
    assert(poll(&p, 1, 1000) == 1 && (p.revents & POLLIN));
    close(fd);
}

static int frame(AHardwareBuffer *source, AHardwareBuffer *next) {
    int ready = -1, extra = -1;
    int made = snapdragon_frame(source, next, &ready, &extra);
    waitFor(ready);
    waitFor(extra);
    return made;
}

static void checkLayers(AHardwareBuffer **buf) {
    snapdragon_reset();
    for (int i = 0; i < 2; ++i) {
        AHardwareBuffer_Desc desc;
        AHardwareBuffer_describe(buf[i], &desc);
        void *data;
        assert(!AHardwareBuffer_lock(buf[i], AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN, -1, nullptr, &data));
        for (int y = 0; y < h; ++y) {
            for (int x = 0; x < w; ++x) {
                int local = x - 800 - 32 * i;
                bool foreground = local >= 0 && local < 192;
                bool hud = x >= 884 && x < 888;
                unsigned c = hud ? 0 : foreground ? 160 + pattern(local, y) / 3 : 16 + pattern(x, y) / 3;
                ((uint32_t *)data)[y * desc.stride + x] = 0xff000000 | c * 0x010101;
            }
        }
        assert(!AHardwareBuffer_unlock(buf[i], nullptr));
        assert(frame(buf[i], buf[2]) == i);
    }
    AHardwareBuffer_Desc desc;
    AHardwareBuffer_describe(buf[2], &desc);
    void *data;
    assert(!AHardwareBuffer_lock(buf[2], AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN, -1, nullptr, &data));
    int error = 0, repeat = 0, lost = 0;
    for (int y = 32; y < h - 32; ++y) {
        for (int x = 760; x < 1060; ++x) {
            unsigned c = ((uint32_t *)data)[y * desc.stride + x] & 255;
            if (x >= 884 && x < 888) {
                lost += c > 15;
                continue;
            }
            bool target = x >= 816 && x < 1008;
            error += (c > 127) != target;
            repeat += (x >= 800 && x < 992) != target;
        }
    }
    assert(!AHardwareBuffer_unlock(buf[2], nullptr));
    printf("foreground mask errors=%d vs repeat=%d, lost HUD pixels=%d\n", error, repeat, lost);
    assert(error < repeat && lost == 0);
}

int main() {
    setbuf(stdout, nullptr);
    if (!snapdragon_supported()) return 2;
    AHardwareBuffer_Desc desc{};
    desc.width = w;
    desc.height = h;
    desc.layers = 1;
    desc.format = AHARDWAREBUFFER_FORMAT_R8G8B8A8_UNORM;
    desc.usage = AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_GPU_COLOR_OUTPUT |
        AHARDWAREBUFFER_USAGE_CPU_READ_OFTEN | AHARDWAREBUFFER_USAGE_CPU_WRITE_OFTEN;
    AHardwareBuffer *buf[3];
    for (auto &b : buf) assert(!AHardwareBuffer_allocate(&desc, &b));
    fill(buf[0], 0, true);
    fill(buf[1], 0, true);
    double start = ms();
    assert(frame(buf[0], buf[2]) == 0);
    printf("init=%.3f ms\n", ms() - start);
    assert(frame(buf[1], buf[2]) == 1);
    measure(buf[2], true);
    puts("static RGBA passed");
    for (bool detail : {false, true}) {
        fine = detail;
        snapdragon_reset();
        fill(buf[0], 0, false);
        fill(buf[1], 16, false);
        assert(frame(buf[0], buf[2]) == 0);
        assert(frame(buf[1], buf[2]) == 1);
        int shift = measure(buf[2], false);
        assert(shift >= 7 && shift <= 9);
    }
    checkLayers(buf);
    double times[60];
    for (int i = 0; i < 60; ++i) {
        start = ms();
        assert(frame(buf[i % 2], buf[2]) == 1);
        times[i] = ms() - start;
    }
    std::sort(times, times + 60);
    printf("1080p idle, 60 frames p50=%.3f ms p95=%.3f ms\n", times[29], times[56]);
    snapdragon_stop();
    for (auto b : buf) AHardwareBuffer_release(b);
    return 0;
}

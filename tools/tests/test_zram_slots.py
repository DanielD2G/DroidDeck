from pathlib import Path
import platform
import sys
import shutil
import subprocess
import tempfile
import unittest


PRELOAD = Path(__file__).resolve().parents[1] / "linuxfs/preload/zram.c"


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class ZramSlotsTest(unittest.TestCase):
    @unittest.skipUnless(platform.system() == "Linux", "needs Linux syscalls")
    def test_hot_chunk_skips_pagemap_until_eviction_or_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "trim"
            subprocess.run(["cc", "-Wall", "-O2", "-I", str(PRELOAD.parent), "-x", "c",
                            "-", "-o", str(exe), "-pthread", "-ldl"], input=TRIM, text=True, check=True)
            subprocess.run([exe], check=True)

    def test_aligned_chunks_keep_distinct_heat_history(self):
        source = PRELOAD.read_text()
        parts = [
            "#include <stdint.h>\n#include <stddef.h>\n#include <stdio.h>\n#include <string.h>",
            source[source.index("#define ZR_CHUNK"):source.index("#define ZR_HEAT_MAX")],
            "static unsigned long zr_page;",
            source[source.index("static struct zr_slot {"):source.index("static uint16_t zr_gen")],
            source[source.index("static struct zr_slot *zr_slot("):source.index("static unsigned long zr_trim(")],
            CHECKS,
        ]
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "slots"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", "-x", "c",
                            "-", "-o", str(exe)], input="\n".join(parts), text=True, check=True)
            subprocess.run([exe], check=True)


CHECKS = r"""
int main(void) {
  const unsigned long count = sizeof(unsigned long) == 4 ? 1536 : 16384;
  for (zr_page = 4096; zr_page <= 65536; zr_page *= 4) {
    for (unsigned long step = ZR_CHUNK; step <= 2 * ZR_CHUNK; step *= 2) {
      memset(zr_slots, 0, sizeof(zr_slots));
      for (unsigned long i = 0; i < count; i++) {
        unsigned long addr = i * step;
        if (zr_slot(addr, 0) != NULL) return 1;
        struct zr_slot *slot = zr_slot(addr, 1);
        slot->pushed = (uint16_t)(i + 1);
        slot->skip = (uint8_t)(i % 128);
      }
      unsigned long kept = 0;
      for (unsigned long i = 0; i < count; i++) {
        struct zr_slot *slot = zr_slot(i * step, 0);
        if (!slot) continue;
        if (slot->pushed != i + 1 || slot->skip != i % 128) return 2;
        kept++;
      }
      if (kept != count) {
        fprintf(stderr, "page=%lu step=%lu retained=%lu/%lu\n", zr_page, step, kept, count);
        return 3;
      }
      if (zr_slot(zr_page, 0) != NULL) return 4;
    }
  }
  return 0;
}
"""


TRIM = r"""
#include "zram.c"
#include <assert.h>
#include <stdio.h>

static void visit(int fd, int force, int expect_read) {
  assert(lseek(fd, 0, SEEK_SET) == 0);
  zr_cursor = 0;
  zr_visits = 1;
  assert(zr_trim(fd, 0, ZR_CHUNK, 1, force, 0, ~0UL) == 0);
  assert(zr_cursor == ZR_CHUNK && zr_visits == 0);
  assert(lseek(fd, 0, SEEK_CUR) == (off_t)(expect_read * ZR_CHUNK / zr_page * sizeof(uint64_t)));
}

int main(void) {
  FILE *pagemap = tmpfile();
  assert(pagemap);
  int fd = fileno(pagemap);
  for (zr_page = 4096; zr_page <= 65536; zr_page *= 4) {
    assert(zr_visit_limit(1, 2, 1) == 512);
    assert(zr_visit_limit(1, 2, 256 * ZR_CHUNK / zr_page) == 1024);
    assert(zr_visit_limit(1, 2, ~0UL) == 2048);
    assert(zr_visit_limit(0, 2, ~0UL) == ZR_INLINE_CHUNKS);
    assert(zr_visit_limit(1, 3, 1) == ZR_FAILED);
    assert(zr_visit_limit(1, 1, 1) == ZR_FAILED);
  }
  zr_page = 4096;
  zr_visits = zr_visit_limit(1, 2, 1);
  zr_trim(-1, 0, 600 * ZR_CHUNK, 1, 0, 0, ~0UL);
  assert(!zr_visits && zr_cursor == 512 * ZR_CHUNK);
  zr_visits = zr_visit_limit(1, 2, 1);
  zr_trim(-1, 0, 600 * ZR_CHUNK, 1, 0, zr_cursor, ~0UL);
  assert(zr_visits == 512 - 88 && zr_cursor == 600 * ZR_CHUNK);
  assert(ftruncate(fd, ZR_CHUNK / zr_page * sizeof(uint64_t)) == 0);
  struct zr_slot *slot = zr_slot(0, 1);
  slot->gen = zr_gen;
  slot->skip = 2;
  visit(fd, 0, 0);
  assert(slot->skip == 1);
  visit(fd, 1, 1);
  assert(slot->skip == 1);
  slot->pushed = 1;
  visit(fd, 0, 1);
  assert(slot->skip == 0);
  slot->pushed = 0;
  visit(fd, 0, 1);
  return fclose(pagemap);
}
"""


STRIDE_PROGRAM = r"""
#include "zram.c"
#include <assert.h>

static void check(unsigned long page, unsigned long stride, unsigned long count) {
    zr_page = page;
    memset(zr_slots, 0, sizeof(zr_slots));
    for (unsigned long i = 1; i <= count; i++) {
        struct zr_slot *s = zr_slot(i * stride, 1);
        s->pushed = i % 64 + 1;
        s->skip = ZR_SKIP;
    }
    for (unsigned long i = 1; i <= count; i++) {
        struct zr_slot *s = zr_slot(i * stride, 0);
        assert(s && s->pushed == i % 64 + 1 && s->skip == ZR_SKIP);
        assert(!zr_slot(i * stride + page, 0));
    }
}

int main(void) {
    check(4096, ZR_CHUNK, 3072);
    if (sizeof(unsigned long) >= 8) {
        check(4096, ZR_CHUNK, 12288);
        check(16384, ZR_CHUNK, 12288);
        check(4096, 128 * ZR_CHUNK, 512);
    }
    return 0;
}
"""


@unittest.skipUnless(sys.platform == "linux" and shutil.which("cc"), "needs Linux preload headers and cc")
class ZramStrideSlotTest(unittest.TestCase):
    def test_aligned_chunks_keep_their_page_out_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "slots"
            subprocess.run(["cc", "-O2", "-pthread", "-I", str(PRELOAD.parent), "-x", "c", "-", "-o", str(binary)],
                           input=STRIDE_PROGRAM, text=True, check=True)
            subprocess.run([str(binary)], check=True, timeout=10)

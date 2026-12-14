import unittest

from tools.experiments.fex_stats import HEADER, SLOT, delta, snapshot


def capture(*entries, build=b'example', stride=SLOT.size):
    size = HEADER.size + len(entries) * SLOT.size
    body = HEADER.pack(2, 2, stride, build, HEADER.size, size)
    for tid, ticks in entries:
        nxt = len(body) + SLOT.size
        body += SLOT.pack(0 if nxt == size else nxt, tid, ticks, *([0] * 11))
    return body


class FexStatsTest(unittest.TestCase):
    def test_sums_only_same_slots_with_monotonic_counters(self):
        a = capture((1, 10), (2, 5), (3, 100), (4, 7), (5, 20), (0, 6))
        b = capture((1, 12), (2, 10), (3, 50), (5, 20), (4, 40), (0, 10))
        result = delta(a, b, 2000)
        self.assertEqual(2, result['comparedThreads'])
        self.assertEqual(3.5, result['aggregateJitMs'])
        self.assertEqual(2.5, result['maxThreadJitMs'])

    def test_bad_header_truncation_and_circular_list(self):
        valid = capture((1, 1))
        circular = bytearray(valid)
        circular[HEADER.size:HEADER.size + 4] = HEADER.size.to_bytes(4, 'little')
        for data in (b'', valid[:-1], capture((1, 1), stride=96), circular, capture((1, 1), (1, 2))):
            with self.assertRaises(ValueError):
                snapshot(data)

    def test_rejects_invalid_comparisons(self):
        a = capture((1, 10))
        for b, hz in ((a, 0), (capture((1, 12), build=b'other'), 100), (capture((2, 12)), 100)):
            with self.assertRaises(ValueError):
                delta(a, b, hz)

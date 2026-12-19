import sqlite3
import unittest
from pathlib import Path


QUERY = (Path(__file__).resolve().parents[1] / 'experiments/vkd3d_handoff.sql').read_text()


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE thread_state(ts, dur, state, utid, waker_utid, cpu);
            CREATE TABLE thread(upid, utid, tid, name);
            CREATE TABLE process(upid, pid);
            INSERT INTO process VALUES (1, 123), (2, 125);
            INSERT INTO thread VALUES (1, 1, 123, 'game'), (1, 2, 124, 'vkd3d_fence'),
                (1, 3, 126, 'ProxySetSync'), (1, 4, 127, 'SubmitThread'), (2, 5, 125, 'vkd3d_fence');
        """)

    def event(self, ms, tid, source=None, state='R', duration=1, cpu=None):
        self.db.execute('INSERT INTO thread_state VALUES (?,?,?,?,?,?)',
                        (ms * 10**6, duration * 10**6, state, tid, source, cpu))

    def test_clips_to_first_submit_and_excludes_foreign_and_unrelated_wakers(self):
        self.event(10, 3, 2)
        self.event(12, 3, 5)
        self.event(13, 4, 2)
        self.event(20, 4, 1)
        self.event(23, 4, 1)
        self.event(60, 3, 2)
        self.event(80, 3, 2)
        self.event(5, 1, state='Running', duration=7, cpu=2)
        self.event(12, 1, state='S', duration=2)
        self.event(14, 1, state='R+', duration=1)
        self.event(15, 1, state='D', duration=1)
        self.event(16, 1, state='Running', duration=9, cpu=7)
        row, = self.db.execute(QUERY)
        self.assertEqual((2, 1, 1), (row['intervals'], row['matched'], row['no_submit']))
        self.assertEqual((50, 10, 6, 4), (row['period_ms'], row['handoff_ms'], row['running_ms'], row['cpu6plus_ms']))
        self.assertEqual((1, 2, 1), (row['runnable_ms'], row['sleep_ms'], row['other_ms']))

    def test_incomplete_scheduler_coverage_is_counted_and_excluded(self):
        self.event(10, 3, 2)
        self.event(25, 4, 1)
        self.event(50, 3, 2)
        self.event(10, 1, state='Running', duration=14)
        row, = self.db.execute(QUERY)
        self.assertEqual((1, 0, 0), (row['intervals'], row['matched'], row['no_submit']))
        self.assertIsNone(row['handoff_ms'])

    def test_slowest_windows_rank_by_period_not_handoff(self):
        for i in range(20):
            start = 10 + 50 * i
            self.event(start, 3, 2)
            self.event(start + (7 if i == 19 else 9), 4, 1)
            self.event(start, 1, state='Running', duration=12, cpu=3)
        self.event(1030, 3, 2)
        row, = self.db.execute(QUERY)
        self.assertEqual((70, 7, 7), (row['slow_period_ms'], row['slow_handoff_ms'], row['slow_running_ms']))

-- Android Perfetto "sched" trace. Adapt the two consumer thread names to the engine.
WITH
wake AS (
  SELECT t.upid, p.pid, s.ts, t.name AS consumer, w.name AS producer, w.tid AS producer_tid
  FROM thread_state s
  JOIN thread t USING (utid)
  JOIN thread w ON w.utid = s.waker_utid AND w.upid = t.upid
  JOIN process p ON p.upid = t.upid
  WHERE s.state = 'R' AND t.name IN ('ProxySetSync', 'SubmitThread')
),
fence AS (
  SELECT upid, pid, ts AS start_ts, lead(ts) OVER (PARTITION BY upid ORDER BY ts) AS next_ts
  FROM wake WHERE consumer = 'ProxySetSync' AND producer = 'vkd3d_fence'
),
handoff AS (
  SELECT f.upid, f.pid, f.start_ts, f.next_ts, min(w.ts) AS submit_ts
  FROM fence f LEFT JOIN wake w ON w.upid = f.upid AND w.ts > f.start_ts AND w.ts < f.next_ts
    AND w.consumer = 'SubmitThread' AND w.producer_tid = f.pid
  WHERE f.next_ts > f.start_ts
  GROUP BY f.upid, f.pid, f.start_ts, f.next_ts
),
slices AS (
  SELECT h.upid, h.start_ts, s.state, s.cpu,
    min(s.ts + s.dur, h.submit_ts) - max(s.ts, h.start_ts) AS ns
  FROM handoff h JOIN thread t ON t.upid = h.upid AND t.tid = h.pid
  JOIN thread_state s ON s.utid = t.utid AND s.dur > 0
    AND s.ts < h.submit_ts AND s.ts + s.dur > h.start_ts
),
totals AS (
  SELECT upid, start_ts, sum(ns) AS covered,
    sum(CASE WHEN state = 'Running' THEN ns ELSE 0 END) AS running,
    sum(CASE WHEN state IN ('R', 'R+') THEN ns ELSE 0 END) AS runnable,
    sum(CASE WHEN state = 'S' THEN ns ELSE 0 END) AS sleeping,
    sum(CASE WHEN state = 'Running' AND cpu >= 6 THEN ns ELSE 0 END) AS prime
  FROM slices GROUP BY upid, start_ts
),
intervals AS (
  SELECT h.*, submit_ts - start_ts AS gap, running, runnable, sleeping, prime,
    CASE WHEN submit_ts - start_ts = covered THEN 1 ELSE 0 END AS complete
  FROM handoff h LEFT JOIN totals USING (upid, start_ts)
),
ranked AS (
  SELECT *, row_number() OVER (PARTITION BY upid, complete ORDER BY next_ts - start_ts DESC, start_ts) AS pos,
    count(*) OVER (PARTITION BY upid, complete) AS n
  FROM intervals
)
SELECT pid, count(*) AS intervals, sum(complete) AS matched,
  sum(CASE WHEN submit_ts IS NULL THEN 1 ELSE 0 END) AS no_submit,
  round(avg(CASE WHEN complete THEN next_ts - start_ts END) / 1e6, 3) AS period_ms,
  round(avg(CASE WHEN complete THEN gap END) / 1e6, 3) AS handoff_ms,
  round(avg(CASE WHEN complete THEN running END) / 1e6, 3) AS running_ms,
  round(avg(CASE WHEN complete THEN prime END) / 1e6, 3) AS cpu6plus_ms,
  round(avg(CASE WHEN complete THEN runnable END) / 1e6, 3) AS runnable_ms,
  round(avg(CASE WHEN complete THEN sleeping END) / 1e6, 3) AS sleep_ms,
  round(avg(CASE WHEN complete THEN gap - running - runnable - sleeping END) / 1e6, 3) AS other_ms,
  round(avg(CASE WHEN complete AND (pos - 1) * 20 < n THEN next_ts - start_ts END) / 1e6, 3) AS slow_period_ms,
  round(avg(CASE WHEN complete AND (pos - 1) * 20 < n THEN gap END) / 1e6, 3) AS slow_handoff_ms,
  round(avg(CASE WHEN complete AND (pos - 1) * 20 < n THEN running END) / 1e6, 3) AS slow_running_ms
FROM ranked GROUP BY upid, pid;

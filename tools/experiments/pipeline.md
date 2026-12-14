# Local game pipeline profiler

Run from the checkout on a host with Python 3.10+, ADB, and a current Perfetto
`trace_processor_shell` supporting `query --no-agent`. Set `TRACE_PROCESSOR` to its path if needed.
Use a developer-enabled DroidDeck session with a focused, full-screen local game on one
`droiddeck_wayland_game` layer. Pick the game, load a save and confirm the render settings first.
Capture reads the session and runs a bounded Perfetto trace and guest sampler.
It leaves game settings, process lifetime and profiling options under the caller's control.
The pacing command uses the device-wide SurfaceFlinger TimeStats counters. Avoid concurrent captures.
Store output locally. Traces can contain process names, app activity and input timing.

## Normal collection

Use a new destination for each run. Confirm the same camera, game state, scene, temperature,
refresh, limiter, frame generation and shader warmup throughout. Presentation rates include
generated frames if interpolation is enabled. To measure original frames, disable all generation
and verify that setting in the runtime log. The example measures four runs in acquisition order.

```sh
D=tools/experiments
R=app/build/reports/pipeline-example
python3 "$D/pipeline_capture.py" --serial "$ANDROID_SERIAL" --fps 30 --control "$R/a1"
python3 "$D/pipeline_capture.py" --serial "$ANDROID_SERIAL" --fps 30 "$R/b1"
python3 "$D/pipeline_capture.py" --serial "$ANDROID_SERIAL" --fps 30 "$R/b2"
python3 "$D/pipeline_capture.py" --serial "$ANDROID_SERIAL" --fps 30 --control "$R/a2"
python3 "$D/pipeline_profile.py" "$R/b1" > "$R/b1.json"
python3 "$D/pipeline_profile.py" "$R/b2" > "$R/b2.json"
python3 "$D/pipeline_profile.py" --overhead "$R/a1" "$R/b1" "$R/b2" "$R/a2" > "$R/cost.json"
```

`--seconds` accepts 3–30. `--cntfrq` takes the verified ARM counter frequency in Hz.
Without it FEX reports raw ticks. The sampler reads stable SHMStats v2 slots across its own
window. It reports accumulated JIT work across threads and misses. JIT work excludes execution
of already translated game code. The sampler uses its own endpoints, which can differ from the
display window. Unavailable stats are explicit. Check PID, app, focus, resolution, APK metadata
and refresh at both ends. The capture folder includes a SHA-256 manifest that detects accidental
edits. Keep analysis results outside it. Use the same host code for a comparison.

Read `profilerExtraMs` as the paired difference in mean ms per presentation between B and A.
Controls include the same screen polling. Compare both pairs and `repeatSpreadMs`, read `flags`
and check both full reports for trace integrity. Thermal status changes, changed CPU caps,
opposite directions, scene drift or lost data limit inference. A flat result under a frame cap
can hide work paid from slack.

## Reading a profile

- `frames` contains complete, half-open intervals between consecutive real layer presentations.
  `screen` summarizes all, late (> target period + 1 ms), and other intervals. Use
  `perWallSecondMs` to avoid attributing extra work to stalls simply because they are longer.
  Ready-to-present deltas and the intervals between successive ready timestamps are independent
  of CPU timing. A negative ready interval indicates reordered readiness. Layer timestamps
  cannot identify the input event that produced a frame or measure photon emission.
- The host aligns MONOTONIC to BOOTTIME using Perfetto clock snapshots. It rejects spread above
  1 µs, missing history, changed refresh and trace loss. `excludedIntervals` counts edges outside
  the common recording. The screen-only control retains MONOTONIC. `--diagnostic` permits
  mixed-refresh archived data with an explicit warning field, exclusively for investigating traces.
- `cpu.*` measures scheduled CPU time. `runnable.*` is ready time waiting for CPU.
  `blocked.*` and `ioWait.*` report uninterruptible waits, with I/O marked only when known.
  Unknown main-thread time remains unassigned. Thread roles use the game process, UID and Linux
  names, which can be truncated. Inspect `topThreads`, `wakeToRunMs` (runnable intervals with
  observed wakers), and `cpuResidence` by CPU. Frequencies are time-weighted between observations.
  When the observed names match, `proxyToSubmit` measures from a VKD3D fence waking
  ProxySetSync to the first main-thread wake of SubmitThread in the same cycle. It requires
  complete main-thread state coverage and reports matched cycles separately.
  Game main and workers can include FEX, driver and Wine work on the same thread.
- InputReader, InputDispatcher, pad, Wine input, audio, Steam, VKD3D/DXVK, Gamescope, frame-gen,
  DroidDeck, kernel and SurfaceFlinger threads are reported when observed. Android slices
  are scoped to the named services, and display-wide FrameTimeline spans can include other layers.
  Missing keys mean no observed activity. Inspect the raw Perfetto trace for call ordering.
- `memory.deltas.major/minor` are process faults. Other VM counters and KGSL busy fraction
  in `deviceMemory` cover the device. These have a separate ADB sampler with a 10 ms
  /proc/uptime resolution and no per-frame interpolation. Both use interior samples only. `device.gpuKHz.*` covers
  intervals bracketed by frequency events. No inference is made outside them.
- Durations in parallel lanes overlap. Multiple workers can exceed one core-second per
  second. Wakes and simultaneous CPU/GPU activity show temporal association, never a causal
  chain. Each frame entry describes work during its display interval. Work can be queued
  multiple frames ahead. Do not add lanes to estimate the benefit of removing a stage.

## Optional detailed runs

Use [Turnip tracing](vkd3d-turnip/README.md#gpu-timestamps) in a separate session for full
GPU detail. Enable cmd_buffer, render_pass, compute, compute_indirect and clear_blit tracepoints
and print_csv. When active, capture takes KGSL clock readings before and after sampling on
supported Adreno hardware (19.2 MHz device timer). Provide the matching process's single-context
CSV.gz covering the full interval with complete buffers on both sides. Check its identity.
For older standalone traces provide both clock files explicitly.

```sh
python3 "$D/pipeline_profile.py" "$R/deep" --turnip trace.csv.gz > "$R/deep.json"
python3 "$D/pipeline_profile.py" --trace android.pftrace --pid "$GAME_PID" --pacing pacing.json \
  --turnip trace.csv.gz --pre cal-pre.json --post cal-post.json > "$R/archive.json"
```

GPU regions, unclassified time inside command buffers and gaps between them partition
each display interval. Overlapping command buffers are rejected. Gaps can include execution
by other queues. `cpuMsDuringBufferGaps` intersects scheduled slices with those exact gaps.
`turnip.hotspots` uses compute hashes and render pass signatures, which can combine distinct
draws. Each interval's `gpuHotspotNs` maps rank to time inside those top regions.
This is a subset of the GPU partition. The error bound refers to clock alignment. Timestamp commands also perturb execution.

To add VKD3D queue spans, collect `VKD3D_QUEUE_PROFILE` with `VKD3D_QUEUE_PROFILE_ABSOLUTE=1`
and pass `--queue events.jsonl.gz --queue-to-boot-ns OFFSET` using a separately verified
BOOTTIME minus host QPC offset in ns. Check the game's clock implementation. The reader
requires enclosing Present calls and unions overlapping events within each category.
These are host observations of queue activity. Never guess alignment from the first frame.

## Android GPU hardware counters without root

Check the manufacturer's Perfetto sources first.

```sh
adb -s "$ANDROID_SERIAL" shell getprop graphics.gpu.profiler.support
python3 "$D/pipeline_counters.py" --serial "$ANDROID_SERIAL"
```

If the catalog is empty and Android provides `gpu_counter_producer`, check for an existing
instance with `adb -s "$ANDROID_SERIAL" shell pidof gpu_counter_producer`. With none running,
start the official Android producer in a dedicated foreground terminal. Stop only your own
foreground process after capture.

```sh
adb -s "$ANDROID_SERIAL" shell -tt gpu_counter_producer -f
```

From another terminal, list the catalog again. Use the advertised producer name and IDs.
For example, on the TB323FU the following IDs select texture fetch stalls, L2 stalls on
system memory, time spent in compute and ALU utilization. The catalog varies by device.
No system property changes or modified drivers are required on this firmware.

```sh
python3 "$D/pipeline_counters.py" --serial "$ANDROID_SERIAL"
python3 "$D/pipeline_capture.py" --serial "$ANDROID_SERIAL" --fps 30 --producer gpu.counters \
  --counter 107 --counter 111 --counter 39 --counter 143 "$R/counters"
python3 "$D/pipeline_profile.py" "$R/counters" > "$R/counters.json"
```

The profiler validates the requested IDs and 5 ms sampling period against the advertised
catalog and saves their descriptions. Review `missingGpuCounters` and actual sample spacing.
`deviceGpuCounters` retains raw values, units, timestamps and arithmetic sample statistics.
`frames[].deviceGpu` groups samples by timestamp. Counters can integrate over an earlier
time range or use different denominators. Averages are unweighted sample summaries. Check
for stale vendor assumptions, e.g. a fixed peak clock in the utilization description.
An empty map gives no hardware evidence. Device-wide counters alone cannot assign a cache
miss to a shader. No counters are requested in the default capture.

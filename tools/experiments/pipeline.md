# Local game pipeline profiler

Run from the checkout on a host with Python 3.10+, ADB, and a current Perfetto
`trace_processor_shell` supporting `query --no-agent`. Set `TRACE_PROCESSOR` to its path if needed.
Use a developer-enabled DroidDeck session with a focused, full-screen local game on one
`droiddeck_wayland_game` layer. Pick the game, load a save and confirm the render settings first.
Capture reads the session and runs a bounded Perfetto trace and guest sampler.
It leaves game settings, process lifetime and profiling options under the caller's control.
The pacing command uses the device-wide SurfaceFlinger TimeStats counters. Avoid concurrent captures.
Store output locally. Traces can contain process names, app activity and input timing.

## Run a session from one command

Use the exact serial and installed package. The CLI stores each run in a new private directory
under `~/.local/share/droiddeck-lab`, outside Gradle's build tree. Override with `--out` and a
new path. Keep these files private. Screenshots, sample paths, traces and command output can
contain player data. The report works offline in a browser. No server is needed.

```sh
export ANDROID_SERIAL=HA2PLGSY
export DROIDDECK_PACKAGE=com.danielg.droiddeck
tools/droiddeck-profile batch tools/experiments/pipeline_status.json
tools/droiddeck-profile capture --adreno --scene-check
```

`capture` attaches to a focused local game. It leaves the game running. `run` starts Steam
from IDLE and launches a Steam app by numeric ID. A plain launch only waits for game frames.
Use a recipe to reach a repeatable save. `batch` and `--recipe` read a JSON list of argument
lists for droiddeckctl. Use trusted recipes. A failed step stops execution. Commands run
directly without a shell. Ordinary changes to settings in recipes persist.

This Lenovo example loads Ghost's existing save. It assumes Continue is selected and sends
one gamepad A after the title warmup. Check the two screenshots for actual gameplay. Do not
use the example on a different menu. The 19.2 MHz counter value is specific to the test device.

```sh
tools/droiddeck-profile run 2215430 --deep --close --real-frames --scene-check \
  --recipe tools/experiments/pipeline_ghost_continue.json --cpu-hz 199 --adreno \
  --period-ns 1000000 --seconds 7 --cntfrq 19200000 --fps 30
```

- `--driver /root/.cache/bench/icd.json` selects an installed guest Vulkan ICD for this
  launch only. Use a trusted Linux manifest with an explicit library path and `--close`.
  Before measuring, the profiler checks the library device and inode against executable
  mappings in the focused game process and saves the path and SHA-256 in `driver.json`.
  This verifies presence in the process. It does not prove which device a multi-ICD game uses.
- `--real-frames` temporarily disables the DroidDeck frame generation engine and restores its
  previous value on exit while the session still belongs to that game. Check in-game scaling,
  dynamic resolution and interpolation separately. `--fps` specifies a measurement target.
- `--adreno` starts Android's official producer if available and needed, and stops only the
  producer it launched. A registered catalog is probed automatically. Missing or unsupported
  counters are not evidence of zero activity. Period defaults to 5 ms.
- `--cpu-hz` requests simpleperf user-space PC sampling for the focused PID. This requires
  a profileable or debuggable package and device support. The range is 1–500 Hz. Omit to skip.
  The capture checks loss and thread membership against Perfetto and uses BOOTTIME.
- `--deep` needs `--close` to bound CSV and JSON growth. It requests one-session Turnip CSV
  and absolute VKD3D host events, snapshots file offsets around the measurement and extracts
  complete records. This assumes the Steam compatdata C drive in the default guest library.
  In the generated report, render-pass keys include the draw count range (zero, one,
  then powers of two) to separate passes with the same attachment layout. An absent
  draw count has its own group. Reprocess both sides when comparing older traces.
  Turnip needs the indicated tracepoints and compute shader hashes. Other drivers and APIs
  may omit either source. Enabling deep tracing can add substantial overhead and consume
  hundreds of MB. Use it to locate work. Establish performance in separate light controls.
  If interrupted, check session state, `engine.json`, `restored.json`, pending overrides and
  the exact two paths in `paths.json` before recovering. Never clear another user's settings.
- Automatic queue alignment requires absolute Wine QPC in the monotonic domain and both
  MONOTONIC and MONOTONIC_RAW snapshots agreeing within 1 µs. Supply an independently measured
  `--queue-to-boot-ns` for a different timebase. No offset is fitted to improve the result.

The output includes `raw/` with hashes, `profile.json`, interactive `index.html`, and a GPU
timing workload when available. A single installed Perfetto shell in
`~/.local/share/perfetto/prebuilts` is also recognized. Regenerate in a new output directory
or process an older sealed folder with explicit sidecars. `--capture-only` defers analysis.

```sh
tools/droiddeck-profile report "$RUN" --out "$RUN/recheck"
tools/droiddeck-profile validate "$CONTROL" "$CANDIDATE"
tools/droiddeck-profile symbols --nm "$NDK_BIN/llvm-nm" "$UNSTRIPPED_ELF"
```

`validate` checks stationary captures made with `--scene-check`. Install Pillow on the host
for image comparison. The default limit is 0.065 mean absolute normalized RGB distance
between every pair of central crops reduced to 24×14. Battery span must be within 1 °C.
Override with `--max-distance` and `--max-temperature`. Different CPU caps, thermal action,
mixed refresh, missing evidence or deep profiling disqualify a normal speed comparison.
Exit status 2 marks rejected runs. Equal fingerprints cannot prove identical simulation.
Use the separate ABBA tool below for instrumentation cost.

`symbols` indexes sized functions from unstripped AArch64 ELF files or available dynamic
exports by GNU build ID. New captures read IDs after measurement from mapped libraries with
matching paths and inodes. Re-run `report` after adding a matching symbol file. Unresolved PCs
retain their offsets. Stable FEXMemJIT ranges identify translated work, not x86 functions.
Wine thread names, native library samples and VKD3D host events provide partial visibility
into Wine. They cannot cover every Wine API call.

## Trace identity, dependencies and replay

- SurfaceFlinger tokens connect each unique layer latch to its commit, composite and display.
  `frameLinks` joins host Present, blit and wait records by ID. A Turnip match requires a
  unique output within 2 ms of the host observation and at least three consistent sequence
  offsets. Even a unique GPU completion between two latches is only a candidate. A shared
  engine-to-panel token is unavailable. Generated and dropped outputs can break this mapping.
- `wakePaths` follows actual waker IDs backwards from SubmitThread. Missing state,
  preemption or cycles end the path. `outputPaths` models the final blit using preceding GPU work
  and entry to Present as lower bounds. Neither model measures an entire input-to-panel path.
- `regionCounters` retains consecutive samples whose whole interval lies inside one
  command region after clock uncertainty and whose spacing is at most two requested periods.
  Device-wide integration, concurrent processes and short dispatches limit attribution.
  Graphics signatures group passes with the same attachment characteristics. They do not
  uniquely identify fragment shaders.
- `pipeline_replay.py` replays serial measured command durations without the game.
  Supply a full region key in `--region` from `regionNs` and a hypothetical `--reduce-pct`.
  One model keeps measured gaps and another holds each command to its earliest recorded
  start. One output blit per frame is required. Neither predicts CPU feedback or display FPS.

```sh
python3 tools/experiments/pipeline_replay.py "$RUN/workload.json.gz"
tools/droiddeck-profile vulkan "$TRACE.gfxr" --player "$ARM64_GFXRECON_REPLAY" \
  --driver /root/.cache/dd-performance-1080/icd.json --repeat 2
```

`vulkan` executes an actual trusted GFXReconstruct file on the tablet from IDLE with an
ARM64 Linux player, the guest ICD path and headless WSI. It verifies transfers and requires
Turnip to record completed command buffers. Execution time includes initialization and
instrumentation. Verify pixels or readback separately. Traces using unsupported extensions
or presentation paths can fail. A timing workload contains no resource data and cannot
be converted into a .gfxr file. Capture such files separately with a compatible layer.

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

The profiler validates the requested IDs and requested sampling period against the advertised
catalog and saves their descriptions. Review `missingGpuCounters` and actual sample spacing.
`deviceGpuCounters` retains raw values, units, timestamps and arithmetic sample statistics.
`frames[].deviceGpu` groups samples by timestamp. Counters can integrate over an earlier
time range or use different denominators. Averages are unweighted sample summaries. Check
for stale vendor assumptions, e.g. a fixed peak clock in the utilization description.
An empty map gives no hardware evidence. Device-wide counters alone cannot assign a cache
miss to a shader. No counters are requested in the default capture.

## Repeat a vertex workload with Steam closed

Use [the Turnip geometry experiment](gpu_replay/README.md) with
`tools/droiddeck-profile vertex`. It checks the captured vertex binary, renders indexed draws
on the device and compares candidates in forward and reverse order. The optional clock trace
filters individual submissions. This diagnostic stage has no game frame rate.

## Separate foreground policy from GPU cost

For a standalone workload, capture Android clocks and cooling state without starting Steam.
Use a fresh output directory per condition. Run the exact same workload under the same UID
in a second terminal after recording starts. Record its start and end in device CLOCK_BOOTTIME
nanoseconds. Include a few seconds of trace before and after the test.

```sh
python3 tools/experiments/gpu_policy.py "$OUT" --serial "$SERIAL" --package "$PACKAGE" --seconds 31
python3 tools/experiments/gpu_policy.py "$OUT" --report-only --processor "$TRACE_PROCESSOR" --windows "$OUT/windows.json"
```

The package selects the Android Game Mode query. Foreground packages are recorded separately.
The optional windows file contains ordered, disjoint [start, end) pairs, for example
`[[10000000000,12000000000],[13000000000,15000000000]]`. Omit it for the entire sampling
interval. Only fully enclosed telemetry samples count. GPU residency uses time between adjacent
Perfetto frequency events, clipped to the windows. Keys are kHz. Missing coverage stays unknown.
CPU policy values are ceilings in kHz, temperatures are °C, cooling states are unitless.
The raw sensor map in policy.json retains device IDs and maximum cooling states.
Where readable, `pause-cpuN` reports the individual cooling device state and
`core_ctl.cpuN.{active_cpus,need_cpus,max_cpus}` gives the observed range of core counts
for the group starting at CPU N. Missing files leave the corresponding keys absent.
An affinity mask alone does not establish where a thread ran. Check sched slices and
time-weighted CPU frequencies over the same interval before attributing a speedup.
About once per second the sampler records Android battery status, power sources and
maximum charging current from dumpsys. Only a readable battery current_now supplies
`battery.currentNowUA`. This range retains the device's sign convention in microamps.
Never substitute the maximum charging current for instantaneous current.

Alternate the two foreground conditions in ABBA order. Check focus, missing samples, temperature,
Game Mode and OEM settings for each window. Compare the same workload phases separately from idle
gaps or lighter work. A zero cooling state does not exclude other firmware limits. Sampling uses
ADB and dumpsys at a nominal 250 ms cadence and can perturb the workload. Keep it identical across
conditions and confirm any gain in gameplay without this sampler.

## Distinguish Android composition from work inside the game UID

A normal capture requests `power/gpu_work_period`. The report and the offline viewer show
the observed GPU work for each GPU and UID over the same presentation window. The lower and
upper values put as little or as much active time as possible inside each clipped period.
They bound the reported records only. A missing event, missing clock conversion or an
unidentified game UID leaves attribution unavailable. Overlapping periods on the same GPU
and UID are rejected. Do not add concurrent UIDs or treat the system UID as SurfaceFlinger.
The game's UID can include Steam, Gamescope and the app itself.

`displayLink.displayGpuComposition` counts the FrameTimeline flags on uniquely matched
display frames. These describe Android display composition. They cannot rule out an earlier
Gamescope pass. `composition-after.json` contains the CLIENT and DEVICE rows found in
SurfaceFlinger after capture, outside the performance window. Empty means unavailable.

## Test performance hints on SM8850 and SM8850P

Build with `DROIDDECK_LAB_ADPF=1` for this experiment only. Keep the same lab APK for
all blocks. The switch starts off. It requires the existing game thread hints preference
and agent command permission. It changes neither preferences nor CPU affinity.

Use a stationary, focused, uncapped game with frame generation off. Confirm the panel mode
and the renderer settings first. Start at or below 41.5 °C and stop at 45 °C or any thermal
intervention. Set the serial and package as in the capture example above.

```sh
python3 tools/experiments/adpf_trial.py "$HOME/.local/share/droiddeck-lab/adpf-$(date +%s)" \
    --serial "$ANDROID_SERIAL" --package "$DROIDDECK_PACKAGE"
```

The four 10 s captures run in order A B B A. Each B starts a fresh hint session for the
focused game PID and up to two active VKD3D queue threads. Inspect the recorded TIDs.
A main-only block cannot establish an effect on the queues. The 30 FPS target is fixed
for this test. Reports use the elapsed interval per delivered game frame, including any
waits. This is a proxy for work duration, not a CPU execution measurement. A rejected
session stops the trial. The worker exits after 30 s, on focus loss or thermal intervention.
For manual diagnosis use `tools/droiddeckctl lab-adpf status`, `lab-adpf on` and
`lab-adpf off`. The status includes BOOTTIME, TIDs and the number of reports.

Review each block's policy.json for charging, temperatures and caps. The scene, clocks
and thermal checks must pass before interpreting trial.json. Check whether the measured
main-thread clock increased relative to this run's controls. Look for at least 0.75 ms
saved in **both** orders before testing sustained play at the 30 FPS limit.

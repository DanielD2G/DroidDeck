# Locating stalls in Ghost of Tsushima on Adreno 840

The tools here are opt-in host experiments. They are outside the Proton build and the APK.

## Shortening a test cycle

1. Calculate the missing milliseconds per frame for both the average and the
   worst two seconds. Use the GPU traces to estimate how much of the frame a
   change could affect. Track the stage, proposed change and rejection criterion
   before building. Never count a whole draw as time saved by one shader.
2. Replay the affected subset on the host first. Compare generated binaries,
   spills and occupancy against the control. Run correctness checks on the
   target hardware before launching a game with an experimental driver.
3. Group trials by driver and compiler settings. Warm the complete matching
   archive once before gameplay. Keep the real driver identities and record
   compilation failures, skips and time until the tablet is cool enough.
   For the eight-core Lenovo, use four Fossilize workers on CPUs 0–5 for lab
   prewarms. The two-worker control took 49.081 s and four workers took
   26.956 s for four cold ranges totaling 2304 pipelines per configuration.
   These measurements exclude cache writes and cooling. Retest on other devices.
4. For live switches, keep the process, save, route and display period fixed.
   Use the [four-run comparison](../../../docs/agent-control.md) with equal
   capture durations. Check the active mode each time. For a new ICD that
   requires restarting, keep each launch separate and alternate the launch
   order. Compare thermal limits and the actual rendering settings.
5. Keep diagnostic traces separate from uninstrumented gameplay measurements.
   Test the surviving change on a second title before promoting a default.

## GPU timestamps

Use a single context from DD-Turnip 1.4.2 (Mesa 65315b54f0), CSV output and
`TU_GPU_TRACEPOINT=cmd_buffer,render_pass,compute,compute_indirect,clear_blit`.
The input is a headerless slice starting and ending at command-buffer boundaries.
This game and presentation path provide one output blit per frame. Do not reuse
the model for games with multiple blits or simultaneous GPU queues.

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --fps 30 --workloads > pacing.json
jq '.ms, .slowest5PercentMeanMs, .expensiveShaders' pacing.json
jq '.workloads | .msPerFrame, .renderPasses[:5], .computeShaders[:10]' pacing.json
```

The first frame anchors the clock. The last frame is excluded. The clock runs
between the ends of the last command buffers of successive frames. Transfers
after the blit stay with their original frame. Command duration includes GPU
stalls and tracing overhead. Gaps are unlabelled time, which can include
execution on other contexts. Each percentile ranks its own series independently.
Use `droiddeckctl pacing --sample-presents` without tracing for displayed intervals.

To estimate how much GPU time each stage would have to save over two seconds
at 30 FPS, use the same trace with a 60-frame window.

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --fps 30 --budget-window 60 | jq .budget
```

Each window advances by one frame. The report holds all other durations fixed
and calculates the required percentage cut in compute, render passes or both.
Compute includes indirect dispatches. The combined case scales both stages by
the same percentage. A null percentile means that eliminating the entire stage
would still leave too many windows over budget. The no-gaps calculation removes
only time between buffers and keeps stalls inside commands. This hypothetical
bound cannot establish presentation cadence or attribute a gap to CPU work.

Use `--cost-window 60` to find which work grew in the slowest span. The
report chooses the fastest and slowest windows by total elapsed GPU time,
breaking ties by earliest start. It then measures every stage over those
same two spans. `sharedFrames` counts frames common to both. `initialGap`
goes from the preceding frame's last command end to this frame's first
command start. `intraFrameGap` covers gaps between the remaining buffers.

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --cost-window 60 |
    jq '.windowCosts | {fastestStart, slowestStart, sharedFrames, total, stages, largest: .regions[:5]}'
```

`fastNs` and `slowNs` are totals for the entire window. Positive
`deltaMsPerFrame` means a higher average cost in the slow window.
The stages sum to the elapsed time before rounding. The regions break down
the compute and render stages by shader or attachment configuration. Use
the call counts to check whether more work was submitted. A render group
can include several pipelines and a shader can run with different grid sizes.

Use `--busy-window 60` to rank windows by the sum of command buffer
durations. This separates changes in GPU work from gaps between submissions.
The resulting `busyWindowCosts` uses the same format as `windowCosts` and
excludes gaps from both the ranking and the stage totals. The two options
can select different frames in the same trace. Time inside a buffer still
includes synchronization and instrumentation.

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --busy-window 60 --grids \
    --indirect-env phases-before.json | jq '.busyWindowCosts.regions[:8]'
```

Render groups include draw counts if every pass reports them. Tiled and
sysmem passes are separate groups. `--grids` adds group counts to
direct dispatches. Supply `--indirect-env` only for a capture with indirect
dimensions. Either compute region omits counts if any contributing dispatch
is unaligned. The time per unit divides the entire region time by the total
draws or workgroups and is only reported with positive counts on both sides.
Per-draw time includes pass setup and depends on geometry and pixel coverage.

### Comparing buffer gaps with Android frame times

Add `--timeline` to `turnip_pacing.py` for the raw GPU times in nanoseconds.
Each full frame starts at the preceding frame's last command end, includes
the final output blit end and finishes at the last command end. Each entry in
`gapsNs` gives the preceding end, next start and the preceding buffer's
`simultaneousUse` flag. The first entry crosses the frame boundary. A zero
gap is retained. A blit finishing on the GPU can precede display by several
refreshes.

For the KGSL backend, run this during the same active session just before
and after the measurement, saving the results separately.

```sh
tools/droiddeckctl --serial "$serial" native -- /usr/bin/python3 -c \
  "$(cat tools/experiments/vkd3d-turnip/kgsl_clock.py)" |
  jq -er 'if .ok and .exitCode == 0 then .stdout.text | fromjson else error(.stderr.text) end'
```

Each sample gives a GPU-to-BOOTTIME offset with an uncertainty bound from
the two surrounding clock reads and one 19.2 MHz tick. Verify offset
agreement within those bounds before applying it. Reject a clock reset,
suspend or a missing calibration. Pair only the time range common to the
Perfetto capture and the driver. Use CLOCK_MONOTONIC for the raw Android
presentation series and BOOTTIME for Perfetto after checking its clock
snapshots. Overlap with another process does not by itself prove GPU use.

The optional workload breakdown counts non-overlapping outer regions inside
each command buffer. It excludes nested clear and draw events from the sum.
Each mean uses the entire frame count, including frames without that pass.
Render groups share dimensions, attachment count, load and store bytes per
pixel, UBWC flags and rendering mode. They may include several distinct passes.
The remainder covers time inside buffers outside all four instrumented regions.
It cannot be added to inBuffers or interpreted as GPU idle time.

With the strided driver, match the measured code hashes against the candidate
column of a paired IR3 compilation report. Use `before` for the control built
from the same Mesa revision. A binary hash may change between driver revisions.

```sh
jq --slurpfile ir3 records.json '
  ($ir3[0].changes | map(.after) | unique) as $ids |
  .frames as $n |
  [.workloads.computeShaders[] | select(.id as $id | $ids | index($id))] |
  {regions: length, msPerFrame: ((map(.ns) | add // 0) / $n / 1000000)}
' pacing.json
```

Check how many shader hashes matched before comparing runs. The time in these
regions includes dependencies. It is an upper bound on what eliminating those
regions alone would save with all other timings fixed.

## Compiler statistics without a new game launch

`tu_cmd_buffer.cc` writes the IR3 variant's BLAKE3 into the field called
`cs_sha1`. In this driver `ir3_disk_cache.cpp` serializes the 116-byte
`ir3_info` immediately before the hash. With the game and Steam stopped,
run the following where the Mesa database resides. Pass each part of
`mesa_shader_cache_db` as a separate `--db`. The script needs Python 3 and,
for Zstandard entries, libzstd. It never opens the cache for writing.

```sh
python3 tools/experiments/turnip_ir3.py --db /path/to/part0/mesa_cache.db \
  $(jq -r '.expensiveShaders[].id' pacing.json)
```

For a guest database, run the reader through `droiddeckctl native` in the
guest and pass the selected hex identifiers as arguments. Only the numeric
statistics and identifiers need to leave the guest. Do not substitute a
VKD3D archive or a Steam pipeline archive. For single-file Mesa caches, pass the driver's
`foz_cache.foz` to `--db`. Match the driver cache UUID
when comparing builds. Missing hashes, a different ABI or a changed database
require investigation. Never infer zero cost from a miss. Private loads and
stores can be explicit arrays as well as spills. Max waves is an upper bound,
not measured occupancy. Indirect dispatch sizes and GPU LRZ status require
`MESA_GPU_TRACES=print_csv,indirects` for real values in this driver.

For a separate diagnostic run, capture the settings of the traced process
in a JSON object with an `env` dictionary. Include only the selected tracing
variables. The default CSV output alone reports dummy zeros for these fields.

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --workloads \
  --indirect-env phases-before.json > workloads.json
```

Check that the PID and context match the snapshot. The optional `indirect`
report separates empty dispatches from nonempty ones by shader binary and
alignment mode. `gridProduct` sums the products of the three recorded
dimensions. The aligned path records workgroup counts. Interpret unaligned
dispatches separately. Depth passes include the CPU validity flag and a
snapshot of the first fast-clear metadata buffer's direction at pass end.
This field cannot tell how many pixels were rejected. Ignore it for passes
without valid LRZ state. The extra GPU copies can perturb timings, so keep
these runs separate from uninstrumented FPS measurements.

## Avoid a redundant host wait

The control is vkd3d-proton cae8353 plus the DroidDeck-Proton eeeb222d patch
series. In libs/vkd3d/command.c, an allocator release and a subsequent Signal
can enqueue two callbacks for one submission. A successful Vulkan wait already
publishes the internal physical queue's completed timeline value with release
ordering. The candidate reads it with acquire ordering before waiting. It keeps
both callbacks, the host readback barrier and the diagnostic timeout path.

```sh
python3 tools/experiments/vkd3d-turnip/check.py /path/to/vkd3d-proton
```

The check applies the patch to a temporary copy, extracts the two relevant
functions, compiles them with Clang and sanitizers, and simulates waits.
It tests control flow only. It cannot measure Vulkan driver costs, concurrency
or game frame times.

Before any integration, identify CPU-side waits with a short
`VKD3D_QUEUE_PROFILE` capture to a fresh writable Wine path. Check
`WAIT BEFORE SIGNAL`, submission overhead and present waits. Queue trace
timestamps represent CPU-side events and fence observations. Align the
time bases before correlating them with Mesa timestamps. If duplicate waits
are frequent, compare separately built variants with the same warm cache,
scene, affinity and refresh rate and all tracing off. Reject the change if
displayed frametimes fail to improve or synchronization errors appear.

### Queue timing in a saved game

Set `VKD3D_QUEUE_PROFILE` to a new writable path such as
`C:/dd-game-queues.json` for one offline launch. Record the file offsets
at both ends of the gameplay window. After exiting, keep only full lines
between the offsets, excluding any partial records and the menus. For the
single Direct queue, single compute fence sequence in Ghost, run

```sh
python3 tools/experiments/vkd3d_queue.py --ghost gameplay.jsonl.gz
```

The analyzer drops the outer intervals and uses the host timestamps of
Present calls. Worker events can be written out of order. Each region is
clipped to the window and merged across overlapping workers of that kind.
Different regions overlap. The event duration is the lifetime of a fence
notification, which can overlap useful work. The GPU queue view and the
submit track in queue_timeline.c clamp times against earlier completions.
The Ghost breakdown uses the original CPU enqueue marker, the completion
notification and the matching blit ID. The time from notification until
the next Direct submission can include engine work on the CPU. It does
not establish GPU idle time or the cost of emulation. Use a separate
untraced run for performance comparisons.

## Rebuild the Linux and ARM64X components

Run on an ARM64 Docker host with Python 3, clang, git, patch and zstd.
Start with the [DD-Turnip 1.4.2 source archive](https://github.com/Droid-Deck/Drivers-CI/releases/tag/DD-Turnip-v1.4.2)
(SHA-256 `67b10a3bd9a81eb79d1c83b817b6f5af80a6a5acb6dc246c75d3e76324674adf`),
DroidDeck-Proton eeeb222d and a separate clean vkd3d-proton checkout.
All source mounts are read-only. Choose a new output directory.

```sh
git clone https://github.com/HansKristian-Work/vkd3d-proton.git /tmp/dd-vkd3d
git -C /tmp/dd-vkd3d checkout --detach cae8353ed7959c448ac976342052de1ec2b81715
git -C /tmp/dd-vkd3d submodule update --init --recursive
tools/experiments/vkd3d-turnip/rebuild.sh /tmp/DD-Turnip-v1.4.2-source \
    /tmp/dd-vkd3d ../DroidDeck-Proton /tmp/dd-graphics /path/to/stock/vkd3d-proton/i386-windows
DD_GRAPHICS_DIST=/tmp/dd-graphics/dist ./gradlew -PskipRust=true :app:testDebugUnitTest \
    --tests '*GraphicsPackageImportTest' --rerun
```

The build uses the Linux patch series from the archive and the four vkd3d patches
from DroidDeck-Proton. The SDK builds both PE architectures in each ARM64X DLL.
The version templates are filled before Meson runs in a source tree without Git
metadata. PE link timestamps may vary. The DLLs use the same shader translation
and build ID across both variants. Keep separate cache directories for experiments.

- `turnip-control.zip` contains the baseline guest driver. `turnip-candidate.zip`
  adds direct compute constants, zero base specialization and a fast path for
  indirect dispatches with static shader parameters. The pipeline key distinguishes
  [nonzero dispatch bases](https://docs.vulkan.org/refpages/latest/refpages/source/vkCmdDispatchBase.html).
  The hardware dispatch still reads the grid from the original GPU address.
  When the shader reads dimensions, aligned buffers can use the existing direct
  load if no further parameters are needed. Other cases retain the scratch copy.
- `turnip-compact.zip` additionally retries scheduling a compute shader with
  private loads and stores once. This can increase cold pipeline creation time.
  Test separately after collecting statistics for the expensive game shaders.
- `vkd3d-control.wcp` and `vkd3d-candidate.wcp` are guest Linux packages.
  Import the WCP in Components. It includes the ARM64X pair and both installed
  i386 libraries. The per-game launcher removes files missing from a selected
  package even when the direct swap would leave that architecture intact.
  The original i386 libraries are required by Proton during prefix setup. The sibling
  ZIPs are raw overlays relative to Proton's files directory, also used to
  check the installed bytes. The candidate combines observed.patch with
  roots.patch. The latter joins adjacent dirty root constants and coalesces
  full constant updates with an existing raw address push. The layout is
  guaranteed by d3d12_root_signature_init_push_constants in state.c.
  check_roots.py compares all 256 bytes over 50,000 generated states,
  including sparse masks, stage visibility, both Vulkan push APIs and 64-bit masks.

## What the host run proves

measure.sh compiles 11 local compute passes, scatter.comp and both grid.comp
variants. They are compiler workloads. No upscaler is enabled by these packages.
The DRM shim simulates the device identity. Submission and GPU execution are
absent. packets.cc reads the primary PM4 stream after vkEndCommandBuffer and
checks dispatch addresses. Each candidate is compared to its control with
12 paired runs in alternating order. Each process compiles a fresh pipeline.
The recording sample is the median of 20 batches of 8192 push/dispatch pairs
after one warm-up. The reported value is the median of those process medians.
Times include host scheduling noise. STP and LDP count components, including
the preamble. They do not measure physical memory transactions.

## Tablet acceptance

Use the per-game Linux driver and component selections, record prior choices,
and verify the loaded ICD and the two DLL hashes. Keep one scene, camera route,
CPU policy, screen refresh and game graphics configuration. Use independent
warm caches for each pairing. Run the control pair, Turnip alone, vkd3d alone,
both, then control again. Check 1920×1080 source, local play, no frame generation
or scaling, no visual errors, device loss or memory pressure. Compare the
untraced present intervals and p95/p99, missed 33.33 ms deadlines, temperature
and cold stutter separately. Restore the original selections after the trial.
A separate instrumented pass can help with attribution. The indirect compute
trace starts after parameter setup, so the full region is not recoverable wait
time. Shader hashes can change when the generated code changes.

## Whole DIRECT batches on a shared Turnip queue

Use the clean recursive vkd3d-proton checkout at
`cae8353ed7959c448ac976342052de1ec2b81715`. The Proton tree must contain
`eeeb222d4c232e2a1f32b4f638c74d0a60754423` and the working copy of
`patches/vkd3d-proton/0005-vkd3d-interleave-whole-direct-batches.patch`.
Supply both original i386-windows DLLs from the installed Proton. The output
directory must be new. This builds only VKD3D and leaves the driver unchanged.

```sh
exp=tools/experiments/vkd3d-turnip
python3 "$exp/check_interleave.py" "$VKD3D" "$PROTON"/patches/vkd3d-proton/0005-*.patch
bash "$exp/rebuild.sh" --interleave "$VKD3D" "$PROTON" "$OUT" "$I386"
```

The host check compiles the patched C functions with a simulated clock and
semaphore. The ARM64X build checks CHPE metadata and identical export lists.
Compare code sections across rebuilds since PE timestamps vary. Use
`dist/vkd3d-control.wcp` for the base and `dist/vkd3d-candidate.wcp` for
automatic interleaving. Do not set the historical interleave_direct flag.
The candidate bounds complete DIRECT submissions when Turnip uses suspended
render passes and COMPUTE recently used the same physical queue.
`VKD3D_CONFIG=no_staggered_submit` disables the mechanism along with
upstream scheduling heuristics. Use the control WCP for clean comparisons.

The adaptive variant also checks the last successful COMPUTE submission on
the physical queue. If it immediately follows the latest DIRECT signal, the
next DIRECT batch waits on that published DIRECT signal outside the queue
lock. A second COMPUTE submission restores the usual overlap. To isolate this
change, build the same ARM64X targets at `5118d04` and at the candidate revision
in the VKD3D fork, then package the stripped DLLs in `control/` and `candidate/`
with `python3 "$exp/interleave.py" "$OUT" "$VKD3D" "$I386" adaptive`.

For the LRZ comparison, build the Mesa fork at `60a058d` and at the candidate
revision with identical options. Place stripped Linux ICDs named
`libvulkan_freedreno.so` in `control/` and `lrz/`. Run
`python3 "$exp/package.py" "$DD_TURNIP_SOURCE" --lrz "$OUT" "$OUT/dist"`.
Match `lrzImage` and `lrzView` within a capture before interpreting the depth
clear and subsequent passes. `lrzDirSet` reports that a draw set the direction
in the pass. The final direction alone cannot quantify fragment rejection.

Record the same local save, 1920×1080 backbuffer, fixed graphics settings,
120 Hz panel and two 18 s windows. Move the right stick to +0.58 for 1800 ms
then -0.58 for 1800 ms once per window. Record screen presents, GPU busy and
temperature. Profile queue ordering separately with VKD3D_QUEUE_PROFILE and
VKD3D_QUEUE_PROFILE_ABSOLUTE=1. Analyze complete JSON lines with
`python3 tools/experiments/vkd3d_queue.py --ghost trace.jsonl.gz`.
The timestamps describe host events. A longer Present-to-blit interval may
add latency even if throughput improves. Verify other games separately.

## Strided SSBO reads on A8xx

For the standalone IR3 experiment, extract the Linux source bundle from
DD-Turnip v1.5.0 (Mesa 34f66dd5a0da928427228f93a0c83e8d87718b98).

```sh
bash tools/experiments/vkd3d-turnip/rebuild.sh --strided "$TURNIP_SOURCE" "$NEW_OUTPUT"
(cd "$NEW_OUTPUT/dist" && shasum -a 256 -c ./*.sha256)
```

The build applies the Linux driver series, compiles a control, applies
ir3-strided.patch, rebuilds and runs the IR3 delay and disassembly tests on
both. The archives contain guest ARM64 Linux ICDs. The experiment only
changes the offset requested during lowering of eligible scalar SSBO loads.
For non-power-of-two strides in compute loops with multiple rows of threads,
retaining byte offsets keeps adjacent fields visible to NIR vectorization.
The existing robustness checks and final lowering to word offsets still run.
Stores and atomics use the original path.

For an A/B test, keep the same VKD3D build, queue policy and graphics settings.
Precompile the local pipeline archive independently for each ICD. Check the
live ICD path and DLL hashes before sampling. The driver statistics count
instructions outside the preamble and separately estimate stalls. Neither
statistic measures execution time. A DRM shim does not execute the shaders.

## Comparing compute branches on A8xx

```sh
bash tools/experiments/vkd3d-turnip/rebuild.sh --select "$TURNIP_SOURCE" "$NEW_OUTPUT"
(cd "$NEW_OUTPUT/dist" && shasum -a 256 -c ./*.sha256)
```

This pair uses DD-Turnip 1.5.0. Both builds include ir3-strided.patch.
Only turnip-select.zip adds ir3-select.patch. It retries a subset of compute
programs after instruction selection and only on a shader cache miss. The
retry uses the same NIR input, tries global code motion before SSBO lowering
and converts eligible branches into selects. The compiler keeps only the
winning variant in the cache.

Check the generated code against the strided build. Changed programs must
retain the subgroup size and at least the original maximum number of waves,
cut instructions by at least 3%, have no private load/store traffic and avoid
increasing either texture or memory instruction counts, delay slots or the
sum of estimated stalls. Those checks measure static work. A branch can skip
work at runtime, so compare matched regions of the same real scene, including
unchanged shaders as a control. Use non-instrumented runs for the FPS target.
When collecting the compilation report, log the final variant immediately
before ir3_disk_cache_store. Counting both compilations would double-count
programs considered for selection.

Generate both workload reports with --workloads. Match the full BLAKE3 for
each event type and translate only changed code using the paired IR3 report.

```sh
python3 tools/experiments/turnip_compare.py control.json trial.json records.json > paired.json
jq '.msPerFrame, [.pairs[] | select(.group == "changed")]' paired.json
```

The per-frame values divide each time sum by all frames in that capture.
Compare per-call values as well if the number of dispatches differs. Ambiguous
hash changes, new shaders and missing shaders contribute to the unpaired
bucket. Retain that bucket when checking the totals against the GPU profile.

## Direct compute locality on A8xx

Use DD-Turnip 1.5.0 with strided as the reference. The tile build changes only
the traversal of direct compute dispatches with a single Z slice. Its 4×4
workgroup rectangles cover whole 16-row bands when local Y is 4 or 8 and
invocations access corresponding image rows. Texture access patterns and
actual memory traffic cannot be inferred from dispatch dimensions alone.

```sh
bash tools/experiments/vkd3d-turnip/rebuild.sh --tile "$TURNIP_SOURCE" "$NEW_OUTPUT"
python3 tools/experiments/turnip_pacing.py trace.csv.gz --workloads --sysmem --grids > detail.json
python3 tools/experiments/vkd3d-turnip/tile_coverage.py detail.json > tiles.json
```

The sysmem breakdown requires a start and end for the draw IB inside each
pass. Its begin, drawIB and finish fields sum to the render pass time before
rounding. A nested clear can appear after its parent in CSV order. The draw
IB includes occlusion queries and work submitted with the draw list. Compute
and draw durations include stalls between RB_DONE_TS markers. They cannot
identify DRAM traffic or ALU occupancy. The direct grid breakdown excludes
indirect dispatches because their dimensions are unknown at record time.
Use per-call timings alongside the totals. Eligible programs can also run on
ineligible grids in the same frame.

## Private image compression on Turnip

```sh
bash tools/experiments/vkd3d-turnip/rebuild.sh --ubwc "$VKD3D" "$PROTON" "$NEW_OUTPUT" "$I386"
```

Both builds include the same whole-batch interleaving patch from Proton.
The candidate permits driver-selected lossless compression on private committed
2D images with a zero-initialized layout. The normal format list rules and
compression overrides still apply. Placed resources are excluded because
they can inherit contents from aliases or reuse storage with stale metadata.

In the candidate only, VKD3D_DEBUG=info records DDIMAGE lines for successful
color image creations with both dimensions at least 128. The diagnostic excludes
render targets, depth, block-compressed and reserved images. Each line contains
width, height, Vulkan format, D3D12 flags, internal resource flags, heap flags,
requested compression flags and returned mip-zero compression flags. These are
creation counts. They do not measure utilization or memory traffic. Use a private
VKD3D_LOG_FILE on the test machine and keep logs off when benchmarking FPS.

image_layout.c checks the layout flags on synthetic single-mip typed images
using the Linux A8xx DRM shim and the headers of the Mesa source build. It
creates images without rendering. Use a dedicated shim environment and point
VK_DRIVER_FILES at the test ICD. For example, from the Linux build container
with the experiment mounted at /exp and the shim manifest at /lab/icd.json:

```sh
cc -std=c11 -Wall -Werror -I/mesa/include /exp/image_layout.c -lvulkan -o /tmp/layout
export FD_CHIP_ID=0xffff44050A31 XDG_RUNTIME_DIR=/tmp TU_DEBUG=sysmem
export MESA_SHADER_CACHE_DISABLE=true VK_DRIVER_FILES=/lab/icd.json
LD_PRELOAD=/build/src/freedreno/drm-shim/libfreedreno_noop_drm_shim.so /tmp/layout
```

## Adaptive render passes

Build with `bash rebuild.sh --paired /path/to/DD-Turnip-v1.5.0-source /new/output`.
Compare the strided control with the paired ICD using the same VKD3D overlay.
For the paired run set `TU_DEBUG=startup TU_AUTOTUNE_ALGO=paired` so the launcher
does not force sysmem. Verify the process environment and driver mapping.
Use `TU_GPU_TRACEPOINT=cmd_buffer,render_pass,compute,compute_indirect,clear_blit`
and capture the same motion and screen interval for both. From the repo root run

```sh
python3 tools/experiments/turnip_pacing.py trace.csv.gz --workloads --grids > gpu.json
python3 tools/experiments/vkd3d-turnip/paired_cost.py trace.csv.gz gpu.json > passes.json
```

The second command requires the validated range from the same trace. Compare total
render time per frame and display FPS. The mode medians are descriptive. Even
for a common shape, the driver can have different histories for distinct images.
Keep tracing enabled on both sides of a comparison.

## Adreno 8xx KGSL counters

`kgsl_sp.py` is a Linux ARM64 guest diagnostic for KGSL with the A8xx SP event
table. It requests kernel-managed counters and releases them on exit. First run
the capability check with no arguments in an idle DroidDeck session. If permission
is denied or no slots are exposed, skip sampling. If available, use the same
command with `--seconds 18` after the Python source during a measured interval.

```sh
tools/droiddeckctl --serial "$serial" native --timeout 35 -- /usr/bin/python3 -c "$(cat tools/experiments/vkd3d-turnip/kgsl_sp.py)"
```

These are global hardware events. Use the same device with the same foreground
workload and check for counter resets. Sampled wave wait cycles can overlap active
cycles on other waves. Do not sum them or convert their ratios directly to potential
frame time savings.

## Hoisting reads from a bound descriptor

Build with `bash rebuild.sh --hoist /path/to/DD-Turnip-v1.5.0-source /new/output`.
The control is strided. Use the same sysmem mode and VKD3D queue patch on both sides.
The extra NIR predicate allows a 32-bit reorderable scalar load of a read-only
SSBO to move into the regular compute preamble when the entry block already
reads the exact same bindless descriptor. The existing dependency checks must
still prove the address is dispatch-uniform. The predicate does not mark the
load as safe for an early preamble on a dispatch with no invocations.

Run turnip_pacing.py with the same options for both CSV files. Compare hashes
using turnip_compare.py and the before/after compilation records. IR3 counts
the preamble and the main program separately. Do not subtract the preamble
from instrs_count or interpret static stall estimates as GPU time.

## Fragment shader preambles

Use `bash rebuild.sh --fragment /path/to/DD-Turnip-v1.5.0-source /new/output`.
Here the control includes the strided and compute hoist patches. The candidate
also permits the same proof for fragment shaders without discard. A kill
before the entry-block read would invalidate the descriptor proof. Vertex,
binning and tessellation shaders retain the control policy. Compare graphics
and compute separately and verify the visible scene. Compilation statistics
alone cannot predict execution frequency, bandwidth or time savings.

With the Linux DRM shim environment described above, point STRIDED and HOIST
at absolute ICD manifest paths. The test uses only pipeline compilation. It
requires glslangValidator and the Vulkan development headers in the container.

```sh
cc -Wall -Werror -DDD_PARTIAL_SSBO probe.c -lvulkan -o /tmp/probe
python3 -B check_hoist.py /tmp/probe "$STRIDED" "$HOIST"
```

Binding zero is partially bound. The positive case requires a read through the
same descriptor at entry. The conditional-only and divergent-address cases
must keep identical statistics. No command buffers are submitted to a GPU.

## Optional reduced shading rate on Adreno 8xx

Build with `bash rebuild.sh --coarse /path/to/DD-Turnip-v1.5.0-source /new/output`.
Both drivers include the strided and compute preamble passes. The coarse driver
uses the standard rate by default. Enable `coarse_depth` in TU_DEBUG_FILE for
the experimental path. Use a regular file in a private test directory and
provide its absolute path before launch. Preserve all other flags between
runs. The startup TU_DEBUG flags cannot be removed by editing the file.

The switch requests a 2×2 rate on eligible dynamic 1×1 KEEP/KEEP draws in
single-sample color passes with depth. It excludes blending on active color
outputs and shaders with discard, depth or mask writes, framebuffer reads or
memory writes. Turnip reserves input slots for the color and depth attachments
of every dynamic rendering pass. The shader records actual subpass reads,
including read-only inputs, before lowering. Legacy passes with input slots
and custom resolves remain excluded. Fine
details, edges and some overlays may lose definition. Keep results separate
from full-rate rendering even when the swapchain dimensions match.

The pipeline retains color writes, blending and coverage state on A8xx with
pipeline shading rate enabled. Otherwise Turnip may discard the masks after
encoding the static blend registers. Compare both rates with the same ICD.

On Linux ARM64 with Vulkan development files, GCC and glslang installed,
run `bash coarse/run.sh /path/to/libvulkan_freedreno.so /path/to/libfreedreno_noop_drm_shim.so`.
Use the coarse build and its matching Mesa shim. The test records a draw
with color and depth on the emulated A840. It checks for the driver message
at startup and after a file change, and rejects activation with blending,
no depth attachment or an explicit 2×1 rate. It never submits the command
buffer. This test checks the driver's decision only. It cannot measure GPU
time or validate rendered pixels.

Check the mapped driver, shader options and the driver message
`Turnip coarse_depth applied to dynamic fragment rate`. When toggling the
flag off, confirm `Turnip coarse_depth disabled` in Mesa's info log. Check the next
draw sequence and compare captures in the same location. Without confirmation
of the rate switch, do not label a second run as a control.

## Subgroup sharing for uniform reads

Build with `bash rebuild.sh --subgroup /path/to/DD-Turnip-v1.5.0-source /new/output`.
The control includes the strided and compute preamble optimizations. Both
drivers retain the application's requested shading rate.

On A8xx the compiler tries a second variant for a large, register-limited
compute shader on a cache miss. After the dispatch preamble it looks for a
group of four independent, nonvolatile, reorderable, read-only 32-bit SSBO
loads in one block. The descriptor, byte offset and result must all be
uniform in the active subgroup. The loads must use the same descriptor.
Only ALU operations and constants can intervene. A use before the last
load prevents moving that load to the end of the group.

One elected invocation performs the reads and broadcasts each component
to the active lanes. No load crosses a branch or moves into a speculative
preamble. Selection requires at least two additional waves of theoretical
occupancy, unchanged subgroup size, no spills, no increase in category 5
or 6 counts or estimated combined stalls, and at most 3% more instructions.
These static checks do not measure runtime. Inspect the chosen variant after
selection when matching IR3 hashes to a GPU trace. Logging each compiled
alternative will double-count some shaders.

Use `python3 -m unittest discover -s tools/tests -p 'test_turnip*.py'` from
the checkout for the filter and selection tests. Replay the same cache with
an assertion-enabled Mesa build and compare the hashes with the release
build before using an experimental ICD. Keep the usual driver if the shader
compiler fails, rendering changes or repeated runs show no improvement.

The subgroup build also runs `python3 check_subgroup.py /build` against the
same local Mesa tree and static libraries as ir3_delay_test. This uses the
compiler and linker commands from a trusted Ninja build. The test constructs
real NIR for widths 1 through 4, including partial waves, fewer loads, mixed
descriptors, divergent offsets, early uses, address dependencies, intervening
stores, volatile reads and internal shaders. Only the first two positive cases
per width should use an election and broadcasts. Use a build with assertions
enabled to run the NIR validator before and after the transformation.

## Sampled graphics draws

Build a diagnostic ICD and a full-rate control with
`rebuild.sh --draws DD-Turnip-v1.5.0-source new-output-dir`. Use the draws
archive only for profiling. Set `MESA_GPU_TRACES=print_csv`,
`MESA_GPU_TRACEFILE=/private/writable/directory/%p-%i.csv` and
`TU_GPU_TRACEPOINT=cmd_buffer,render_pass,draw`. The control is the hoist
variant used for the record experiment below. Keep sysmem enabled.
Extract a slice of a single context between complete render passes.
Include only whole lines. The slice can start or end inside a frame.

```sh
python3 tools/experiments/turnip_draws.py slice.csv.gz > programs.json
```

A draw is marked if the device frame counter is divisible by eleven while
recording it. Both timestamps use the same decision. Command buffer reuse,
concurrent recording and presentation can move the sample to a different
frame number or leave a pass partly sampled. A static frame counter can even
mark every draw. The analyzer excludes partial samples from both groups.
It also accepts the standard draw events lacking the optional fields.

Compare sampledNs / sampled with controlNs / control within a group. Each
group includes a power-of-two range of draw counts starting at minDraws, so
check sampledDraws and controlDraws per pass too. durationRatio reports
the ratio of those two mean durations where available. The programs array
counts actual time between pairs of timestamps in completely marked passes.
The vs and fs fields identify the binaries of a draw as a pair. They do not
give separate vertex and fragment execution times. descriptorDirty counts
draws with the descriptor dirty bit set before state emission. elements
counts indices or vertices times instances only for knownCalls. Indirect and
multi-draw paths lack that information. Never infer an FPS gain from the trace.

Use `--contrast-radius 4` to compare each group's faster and slower sections.
The unit is a pass. A frame must contain exactly one pass in that group.
Each fully marked pass needs unmarked neighbors on both sides within four
frames. Partial and duplicate passes cannot serve as neighbors. The median
neighbor time ranks the marked passes. The bottom and top quarters each
contain `passesPerSide` samples, with frame numbers breaking ties. A null
contrast means too few samples or no separation between quarters.

All times in the contrast are **sums in ns**. Divide by `passesPerSide`
before comparing per-pass times. For each combination of stage binaries,
indexed flag, element count and instance count, `matchedNs` is the change
in mean time per call multiplied by the smaller call count. Extra calls on
either side contribute their side's mean to `mixNs` with the appropriate
sign. Missing sizes or indexing information go to `unknownNs`. These three
terms sum to `deltaNs` (high minus low time inside draw marks).
`outsideNs` accounts for the remaining change in pass time. Equal call
shapes can differ in data, pixel coverage, cache behavior and clock speed.
The quarters are chosen independently per group. Do not add their deltas
to estimate a frame cost.

## Reusing fields of uniform records

`rebuild.sh --record DD-Turnip-v1.5.0-source new-output-dir` compares hoist
and record without additional tracing. Both drivers include strided and hoist.
Only external A8xx compute shaders using the ISAM.V path are eligible.

The experimental pass looks for two unconditional reads of the same bound
descriptor in a loop header. The first reads four 32-bit words. Other reads
must use the same uniform base plus a fixed byte offset. Only reorderable,
read-only fields strictly between the two reads in branches of that loop
are candidates. At least two duplicate offsets are required. Read each field
once in the header at the widest width used by any participating branch.
Reconstruct narrower reads from the corresponding prefix. This can execute
additional reads when a branch is skipped. Compare actual frame intervals
and output with the unmodified control before considering deployment.

The record build runs `python3 check_subgroup.py /build record` with a
trusted Mesa build tree. To enable NIR validation use a second build with
`-Db_ndebug=false`. Fixtures cover widths one through four, mixed widths,
divergent addresses and descriptors, other buffers, volatile and coherent
access, alignment, the upper boundary, absent loops and duplicate counts.

## Replaying KGSL compute shaders with the DRM shim

Use a separate disposable Linux arm64 build of DD-Turnip 1.5.0. Follow the
Turnip setup in rebuild.sh, applying the Linux distribution patches plus
the patches that produced the measured ICD. For example, a hoist build
uses ir3-strided.patch and ir3-hoist.patch, in that order. Then apply
turnip-kgsl-replay.patch in the Mesa tree, before Ninja. Keep the patched
library in the lab. The packaged drivers omit this instrumentation.

DD-Turnip applies its A2 alpha precision correction on KGSL. The MSM shim
normally skips it. DD_REPLAY_KGSL=1 with FD_CHIP_ID set allows the same
correction on the shim for A8xx and still respects the driver's precision
option. It does not simulate KGSL scheduling or timing. DD_REPLAY_REPORT
requests one DDIR line per compute compilation. Use an ICD manifest that
points to the instrumented library, the matching DRM shim and a local
pipeline archive. Run in a fresh process with Mesa caching disabled.

```sh
export XDG_RUNTIME_DIR=/tmp VK_DRIVER_FILES=/lab/icd.json
export MESA_SHADER_CACHE_DISABLE=true TU_DEBUG=sysmem FD_CHIP_ID=0xffff44050A31
export DD_REPLAY_KGSL=1 DD_REPLAY_REPORT=1
LD_PRELOAD=/build/src/freedreno/drm-shim/libfreedreno_noop_drm_shim.so \
  droiddeck-fossilize-replay --num-threads 5 --graphics-pipeline-range 0 0 \
  --timeout-seconds 60 /lab/steamapp_pipeline_cache.foz > /lab/replay.log 2>&1
```

Check the replay summary for failures and skipped pipelines. Run
`python3 ../turnip_replay.py pacing.json /lab/replay.log > coverage.json`
with a turnip_pacing.py --workloads report. The command returns status 1
after printing the report if a measured compute binary is missing. A binary
may belong to multiple sources or have several possible local sizes. The
report retains all distinct sources and counter sets and charges each
measured region once. Check the hash of the generated code again whenever
a driver, shader cache or compiler setting changes.

To compare two builds from the same archive, add `--candidate /lab/trial.log`.
The report pairs by source digest and workgroup dimensions, removes identical
compilations with their multiplicity and rejects incomplete or ambiguous
pairings. A control binary shared by multiple compilations gets a null
`controlNs`. The reported `changedControlMsPerFrame` sums measured control
time once per uniquely attributable changed binary across both dispatch
types. Only a second GPU trace can establish a change in duration.

When the candidate builds on an intermediate compiler, keep the measured
archive as the first log. The two trial logs can cover a matching subset
of its modules and workgroup sizes.

```sh
python3 ../turnip_replay.py pacing.json measured.log \
    --baseline intermediate.log --candidate trial.log > changes.json
```

The `before` hash and `control` counters now describe the intermediate
build. The time in `controlNs` still comes from the original GPU trace.
The lookup uses the module digest and all three local dimensions, even if
the intermediate binary matches another module in the trace. Multiple
original compilations for this key leave `measuredCode` and `controlNs`
null. A unique key with a shared original binary retains `measuredCode`
but leaves the time null. Unchanged pairs are omitted. The coverage
figures still refer to the complete measured archive.

## Division by subgroup size in compute shaders

`rebuild.sh --wave-div DD-Turnip-v1.5.0-source new-output-dir` builds the
hoist control and a second driver with ir3-wave-div.patch. On A8xx with
a base wave size of 64, a scalar unsigned 32-bit division or remainder by
the subgroup size can use a shift or a mask. The API sizes are powers of
two and IR3 specializes the size later in compilation.

When both the API and hardware require one 64-lane wave and the workgroup
fits, dividing the local invocation index by that size gives zero. Fold this
index before lowering shared memory addresses. Mesa can then replace
constant-address shared accesses with subgroup operations. Skip promotion
if loops remain. Exclude dynamic groups, explicit layouts, initialized
shared storage, volatile or coherent accesses and dereference atomics.
Keep the original workgroup barriers. Use a single 64-bit ballot for the
uniform promotion pass. The first-bit helper requires this representation
until IR3 lowers subgroup operations.

Run `python3 /exp/check_subgroup.py /build wave-div` against both a release
build and a separate build configured with `-Db_ndebug=false`. Replay the
same compute pipeline archive with both instrumented builds and compare
their DDIR rows without relying on replay order. The unit tests verify
integer results, eligibility, barrier scopes and shared read/write counts.
They do not execute compiled kernels on the GPU.

## Interleaving shared arrays

`rebuild.sh --shared3 DD-Turnip-v1.5.0-source new-output-dir` builds the
hoist control and an A8xx compute variant with ir3-shared3.patch.
`--wave-shared` applies that patch followed by ir3-wave-div.patch and runs
both sets of NIR tests. Both modes are opt-in.

The pass looks for triples of equally sized shared float arrays accessed
at the same index within a block. Turnip lays out shared vec3 arrays at
12 bytes per element. Addressing the corresponding vector component keeps
the footprint and the original order of memory operations. Mesa can then
combine adjacent accesses during load/store vectorization. Reject partial
triples, pointer escapes, atomics, explicit layouts, initialization, memory
qualifiers and additional functions. Do not change barrier scopes.

Run `python3 /exp/check_subgroup.py /build shared3` with and without
assertions. The harness checks the lowered byte addresses, stored values,
shared size and barriers for arrays of 64, 512, 1152 and 2304 elements.
It covers reversed reads, two triples, atomics and whole-array copies.
Compare the complete DDIR records with the two separate builds
before measuring a combination. Count category 6 instructions separately
from timing. Different shared bank conflicts can change the cost even if
the number of instructions decreases.

## Sharing consecutive buffer texel fetches

`rebuild.sh --lanes DD-Turnip-v1.5.0-source new-output-dir` compares hoist
against a version with ir3-lanes.patch. A fixed group of 64 in an external
A8xx compute shader can share four to eight uniform consecutive texels.
Each invocation reads a texel at the base plus its lane index, clamped to
the last original index. A read from the corresponding invocation recovers
each vector. This requires MOVS, GETFIBERID, a single descriptor and type,
and a straight-line sequence where the source lanes are active. The pass
leaves variable group sizes, nested control flow and divergent fetches alone.
The NIR tests cover lengths 1 through 8 and rejection paths. Validate
the binaries using the offline build above. Check actual performance on
the uninstrumented driver. Fewer fetch instructions can still cost more
cycles because the result depends on cross-lane reads.

## Gamescope direct presentation at low frame rates

Apply `gamescope-slow-direct.patch` only for lab builds, after the sorted
DroidDeck patches for Gamescope 3.16.29, including 0998. Compile the same
source for both sides. The patch affects only the Wayland backend.
Use the agent's one-session override for the executable. Leave the installed
WSI layer and the release fences in place. The default mode is off.

Set `gamescope_wayland_slow_direct=2` for the adaptive path. Use
`gamescopectl wayland_slow_direct 1` inside the session to measure the
control with identical counters. Compare two equivalent pans after at least
eight output intervals. Check the executable hash, the Steam session and
the DD_SLOW_DIRECT lines in session.log. Each summary covers 90 outputs
in the same mode. Early counts releases detected by the backend's sticky
flag. Forwarded counts only buffers sent through the adaptive exception.
A zero value rules out attributing gains to the new path.

With one opaque base layer filling the SDR output, a valid imported client
buffer and no other reason to composite, eight output intervals averaging
at least two refresh periods allow forwarding. Exit below 1.75 periods.
Each sample contributes at most four periods. Ineligibility, a refresh
change, a nonmonotonic clock or a pause above 150 ms resets the window.
The existing asynchronous scanout wait continues to hold the client buffer.
The 0146 rules still apply to Gamescope's own images. Producer acquire
negotiation is unchanged. Track Android copies and visual correctness as
well as the displayed frame intervals.

## Hardware instruction delays

The [ALU tests](delay/README.md) isolate dependencies in three small Vulkan shaders.
Use the unchanged control and check arithmetic before considering any compiler change.

## Vulkan queue concurrency

The [queue test](concurrency/README.md) measures completion of an independent
draw and compute job across different queue families. A host-only clock mode
checks whether GPU timestamp commands affect the result.

## Scoped resource barriers

The [barrier experiment](barriers/README.md) separates a VKD3D change to
resource scope from an A8xx driver change to repeated idle waits. A dependent
compute chain checks the resulting buffer contents in both orders.

## A8xx dispatch and cache waits

Run `rebuild.sh --occupancy DD-Turnip-v1.5.0-source new-output-dir` to build
the hoist control and the occupancy candidate. Both use strided loads. The
candidate adds the [CCHE change](barriers/README.md) and two IR3 changes.

* A8xx fragment shaders can use a remaining pair of waves if the allocation
  fits an odd number of pairs greater than one and the independent limit
  permits that extra work. Keep the existing dispatch mode otherwise.
* For compute workgroups with Y equal to one, extend byte offsets to the
  existing eligible loop loads with non-power-of-two index multipliers of
  at least 64. The multiplier is in array elements.

The optional VKD3D experiment is built separately with `--scoped`. Record
both binary hashes, warm the cache again, and verify the active mapping and
the backbuffer before comparing presentation intervals. The wave count
reported by IR3 is a capacity estimate. It cannot establish a speedup.

## Compute dispatch parameters and 8×8 wave footprints

Run `rebuild.sh --square DD-Turnip-v1.5.0-source new-output-dir`. The three
Linux packages are cumulative. All keep the workgroup count, local sizes,
dispatch offsets, shader precision and number of pixels.

1. `hoist` uses strided loads and the compute preamble changes.
2. `inline` also applies `turnip-linux.patch`. On A8xx a pipeline without
   dispatch-base support can omit the base offset. If no shader parameter
   remains, there is no driver parameter UBO to bind. The indirect dispatch
   packet still uses the original GPU address. The base flag is in the
   pipeline key. A shader reading the grid must keep its source of dimensions.
3. `square` also applies `ir3-square.patch`. For fixed 2D compute workgroups
   divisible by 16×8 on single-width A8xx with 64 lanes, a tiled wave visits
   four 4×4 tiles in X. Exchange bit 3 of X with bit 2 of Y to visit a 2×2
   array of tiles. This permutes positions inside the same group and preserves
   each 4×4 tile. Require both a texture operation and control flow. Exclude
   shared storage, barriers, derivatives, subgroup communication and unresolved
   invocation indices. The transformation runs once after lowering compute
   system values. It leaves the hardware raster order unchanged.

The build runs `square.c` against Mesa NIR. It replaces the system value
with each physical ID, folds constants and checks the stored logical position
for all eligible dimensions up to 1024 invocations, including non-power-of-two
shapes. Run it with assertions as well using
`python3 check_subgroup.py /path/to/mesa-build square`.
Compare the same pipeline archive for all three builds. Confirm absence of
new spills and occupancy losses. A shorter program or a smaller footprint
does not measure execution time. For a game test, use the same WCP, scene,
clock conditions and camera input. Record the exact ICD and display rate.

### Check indirect drawing with the compute changes

Run `rebuild.sh --square-params DD-Turnip-v1.5.0-source new-output-dir`
to produce a matched pair. Both use strided buffer reads, preamble hoisting,
the compute changes from `turnip-linux.patch` and square workgroups.
Only `square-params` includes the vertex parameter fix described below.
Both run the NIR coordinate checks. The original `square` package is a
negative control on the Adreno 840. It missed 20 of the 1024 output
components on the indirect draw in each of four physical checks.

Use the instance probe below with divisors 0 and 1 and mode `verify`.
Alternate the drivers in A B B A order and reverse the divisor order
between successive driver runs. Run `stats` separately on the corrected
driver. Compare all output components even when the counters agree.
Check the frame times separately in gameplay before drawing conclusions
about performance.

## Draw parameters and instance data in vertex shaders

Run `rebuild.sh --instance DD-Turnip-v1.5.0-source new-output-dir`.
The four private Linux ARM64 packages are cumulative. Hoist is the control.
Params preserves the VS constant invalidation when an indirect parameter
UBO replaces the empty draw state on A8xx without the A850 sysval path.
Instance also compiles an alternate pipeline that can move per-instance
work to the vertex preamble.

Only direct indexed triangle lists with static vertex input and no restart
can take this path. Instance-rate bindings need an explicit zero divisor.
The original first instance remains in the VFD register and base parameter.
Each generated draw has one instance. Its draw parameter carries the
absolute instance index, and reads of DrawID in this variant return zero as
required for a direct draw. The original pipeline is bound again afterwards.
The variant must reduce the size of the body and at least four category 5
instructions without losing waves or adding private loads or stores.
The limit is four instances for 512–2047 indices and 16 for larger draws.
An extra pipeline costs compile time and memory. More draws and state
changes can outweigh the savings. The driver stays experimental.

Reuse narrows the selection to shaders removing at least 64 instructions
and eight category 5 operations. A matching run of indexed draws keeps the
alternate pipeline bound. Before a nonmatching draw Turnip rebinds the
application pipeline. An explicit graphics bind supersedes both variants.
This targets command overhead. No game or shader identifiers are used.
The runtime flag `no_uniform_instance` in `TU_DEBUG_FILE` bypasses selection
in the reuse build without removing its pipeline cache or the indirect
parameter fix. With `TU_DEBUG=startup`, confirm a new `bypassed` or `active`
line from a matching draw before measuring each transition. Previously
recorded command buffers do not change.

In the first 1080p trial, the instance package averaged 28.28 FPS against
28.75 in an earlier trial with a different compute compiler. The first
package added two graphics binds per selected call. Params alone fixed a
reproducible indirect draw error on the A840. Neither finding establishes
a speedup from reuse.

From the instance directory, build the pixel check on Linux with recent
Vulkan headers and a Vulkan 1.3 loader. Run in a private build directory with
the intended ICD selected. It checks a one-row indirect draw immediately
after direct draws, nonzero base vertex and instance, both eligible and
ineligible counts, and untouched pixels.

```sh
cc -O2 -Wall -Wextra -Werror test.c -o check -lvulkan
for stage in vert frag; do
    glslangValidator --target-env vulkan1.2 -V data.$stage -o $stage.spv
    spirv-val --target-env vulkan1.2 $stage.spv
done
for divisor in 0 1; do
    TU_DEBUG=startup,sysmem MESA_SHADER_CACHE_DISABLE=true ./check "$divisor" verify
done
```

Require 1024 values with zero failures for each divisor. The instance and reuse builds
should report `uniform instance active, indices=2304 instances=5` only for
divisor zero. For a compilation-only check under the KGSL shim use
`compile` instead of `verify`. The shim never verifies pixels.

Run `./check 0 stats` and `./check 1 stats` separately with a Vulkan
device supporting `pipelineStatisticsQuery`. This mode adds a query per
row to the same pixel test. It checks input vertices and triangles against
the draw arguments. It also checks that VS and FS invocation counts are
positive on drawn rows and zero on the empty one. Compare invocation
counts with and without `no_uniform_instance` on the same device. Vertex
reuse and fragment helper invocations vary by implementation. Query
boundaries can serialize the GPU. Record timing separately without queries.

## Per-draw pipeline statistics for Turnip

Run `rebuild.sh --invocations DD-Turnip-v1.5.0-source new-output-dir`.
The control uses the indirect parameter fix. The second build adds
the draw sampler and reads the A8xx VS and FS counters at both trace
boundaries. Use a private ICD and writable trace directory.

```sh
export TU_DEBUG=startup,sysmem,nocb
export TU_GPU_TRACEPOINT=cmd_buffer,render_pass,draw
export MESA_GPU_TRACES=print_csv,indirects
export MESA_GPU_TRACEFILE="$PWD/%p-%i.csv"
```

Run the pixel check in `verify` mode for each divisor and compare the
counter deltas for all eight draws with the corresponding `stats` run.
The application's own pipeline queries must leave `sampled=0` on those
draws. Also check that removing `indirects` leaves the marker at zero.
The sampler requires sysmem, no concurrent binning and primary command
buffers without simultaneous use. It skips active primitive counters.
Use a process with fixed debug flags for the entire capture.

Use `python3 tools/experiments/turnip_draws.py trace.csv.gz --contrast-radius 4`
on complete sysmem passes. Check `measuredDraws` and `unmeasuredDraws` before
comparing totals. The measured invocation totals include indirect draws.
For geometry with known counts compare `measuredElements` and
`measuredKnownVS`. The input count includes repeated indices. Fragment
counts can include helper invocations. The contrast uses nearby unmarked
passes to rank each sample, with separate counts of missing draws per
side. Avoid attributing a change in counts to shader cost or coverage
when the sides have different sampling coverage. Use uninstrumented
builds for frame rate comparisons.

For a live byte range, add `--interior-frames --shader-invocations` to
drop both boundary frames and report per-shader estimates. For each
pass group with both sample types, multiply its measured invocations
by (full samples + controls) / full samples and divide by the trace
frame span. Check the raw missing draw, partial pass and missing control
counts before comparing. The frame numbers belong to Turnip. The panel
can have a different count of presents. A missing measurement never
provides evidence that a stage was idle.

Use `--single-draw-order` with `turnip_draws.py` to split repeated
one-draw passes with identical attachment tags. For example, two passes
can use the same shader pair and still have different durations. Each
tag must occur the same number of times in every trace frame. Within
that tag, each ordinal requires an unmarked pass and at least two
marked passes with identical shader hashes, count, instance count and
indexing mode. Check the exclusion reasons and measured sample count.
Divide `controlNs` by `control` to get the mean unmarked pass duration.
The invocation ranges only cover measured draws. Ordering on unmarked
frames is inferred and cannot identify textures, viewport or blend
state. Use fully captured frames and compare independent traces.

## Scheduling independent texture reads

```sh
bash rebuild.sh --texture DD-Turnip-v1.5.0-source new-output-dir
python3 package.py DD-Turnip-v1.5.0-source --texture new-output-dir packages
```

Compare the Linux ARM64 params control with the texture build. Both
include the indirect parameter fix, hoisting and strided loads. Only
the texture build tries another IR3 schedule on A8xx fragment shaders
with long runs of texture instructions between synchronizations. The
first schedule must be free of loops, spills and category 6 accesses.
The alternative prioritizes ready fetches before register allocation.
After allocation it looks at the expected delay of the next two issues
when there are two to eight ready instructions. Each candidate must be
a current DAG head. The dependency graph and final legalization are
unchanged.

Keep the original unless the alternative reduces estimated texture
stalls without increasing the other checked costs or reducing wave
capacity. The Python test compiles both selection predicates from the
patch. Recheck the full pipeline cache as well as the hot subset and
count the actual selections. Compilation time, predicted stalls, GPU
time and frame cadence are separate measurements. Do not enable this
experiment by default on the strength of compiler counters alone.

Run the offscreen check in a disposable Linux directory with Vulkan
1.3 headers, glslang, SPIRV-Tools and the loader installed. Set
`VK_DRIVER_FILES` to the absolute path of a private ICD manifest before
each run. The probe accepts the Adreno 840 used here and CPU Vulkan
devices for checking correctness. Only the hardware path reports
fragment executable statistics. From the experiment directory run

```bash
set -eu
src="$PWD/texture"
work=$(mktemp -d)
cd "$work"
export TU_DEBUG=sysmem MESA_SHADER_CACHE_DISABLE=true
cc -O2 -Wall -Wextra -Werror "$src/test.c" -lvulkan -o probe
glslangValidator -V "$src/work.vert" -o vert.spv
spirv-val vert.spv
for pair in 262-30 332-37
do
    glslangValidator -V "$src/dep-$pair.frag" -o frag.spv
    spirv-val frag.spv
    ./probe "${pair#*-}" "${pair%-*}" 48
done
```

Each invocation checks all 524288 components of the final image against
a CPU reference. Match the instruction count, waves, register count,
NOPs, SY count, estimated SY stalls and category 5 instructions to the
intended compiler variant before interpreting the GPU timestamps in
nanoseconds. These cover a draw including attachment work. Compare
repeated batches with alternating driver and workload order. Check for
clock changes within a batch. Large swings on an unchanged binary
invalidate conclusions based only on the median.

### Two branch experiments on Adreno 8xx

Run from this directory with a fresh destination and the DD-Turnip 1.5.0 source archive extracted locally.

```sh
./rebuild.sh --branches /path/to/DD-Turnip-v1.5.0-source /tmp/dd-branches
cd /tmp/dd-branches/dist
sha256sum -c *.zip.sha256
```

The three archives are independent. Use one at a time. Keep the same resolution, translation libraries, camera path, display refresh rate, and cache preparation. Alternate the order of the control and the candidate. Record thermal state and compare timestamps from the game surface. GPU microbenchmarks and compiler resource estimates alone cannot establish an improvement in game.

| Package suffix | Difference from square-params |
| --- | --- |
| square-params | Control with strided loads, compute preamble, inline and indirect parameters, and square wave layout |
| common | Share pure operations in both entry blocks of a conditional |
| loop-schedule | Try a second instruction schedule on selected compute cache misses |

The common pass runs after CSE in the NIR optimization loop, on external compute and fragment shaders. It uses NIR's instruction set for constants and ALU equivalence, including floating point controls. A matching pair in the first two blocks moves before the conditional. An input defined in only one side cannot match the SSA input on the other. Loads, stores and intrinsics retain their original control flow. An empty arm and a request to avoid flattening both disable the pass. The normal small-branch selection heuristic still applies afterwards. The build runs common.c against the Mesa objects. The cases include unequal subtraction operands, memory operations, a one-sided branch, and a chain evaluated at each of 64 inputs.

The loop schedule uses ordinary branches in the alternative variant. Within loop blocks of at least 64 instructions with at least two SY producers, the scheduler ranks ready instructions by changes in live values, number of dependent operations, remaining dependencies and critical path length. It keeps the DAG, address register checks, delay rules and post-scheduler. The control remains available. A candidate must increase estimated wave capacity with fewer registers, fewer instructions, no extra NOPs, preamble instructions, texture or memory operations, no private spills, the same subgroup width and a lower sum of instructions plus estimated SS and SY stalls. Either stall category can increase on its own. See test_turnip_loop_schedule.py for the boundaries.

The first compilation records whether it emitted a predicated branch or found a loop block eligible for the alternative order. If neither occurred, the alternative cannot change code generation and the compiler skips it. In the local replay of 5367 compute pipelines this reduced alternative compilations from 2235 to 1131. All five accepted alternatives and all final shader binary hashes matched the earlier policy. The remaining retries still cost time on cache misses. Both packages are for controlled tests only. There are no application identifiers, shader hashes or profile changes in either patch.

## Whole-batch depth on Turnip

The optional `turnip-batch-probe.patch` applies to vkd3d-proton
`5118d046d0d72a610d3f5579025ebdd06d030aee` in the performance fork.
It includes the original two-batch scheduler and precedes the adaptive
change. Apply the patch after checking out this revision, before building
the ARM64X libraries. Leave the packaged Proton series alone. The probe
adds recording overhead even in its control mode.

Use one fresh file per process. In the Linux guest, before launching the
game, run the following with `batch_probe.py` from this directory.

```sh
python3 batch_probe.py "$HOME/.cache/batch.bin" create
export VKD3D_TURNIP_PROBE="Z:$HOME/.cache/batch.bin"
```

The WCP and environment override belong only to the test game. Once the
game is rendering, run these commands in the same Linux filesystem.

```sh
python3 batch_probe.py "$HOME/.cache/batch.bin" status
python3 batch_probe.py "$HOME/.cache/batch.bin" select 5 --threshold 16
python3 batch_probe.py "$HOME/.cache/batch.bin" select 2
```

Depth one waits for the last published timeline value. Depth two waits
one batch further back and depth three waits two batches further back.
Inactive compute resets the history. There are no splits within a batch.
The threshold uses VKD3D's command cost estimate, summed across the batch.

| Mode | Depth for light work | Depth at or above threshold |
|---|---|---|
| 1, 2, 3 | Mode number | Mode number |
| 4 | 2 | 1 |
| 5 | 3 | 2 |
| 6, based on previous batch | 3 | 2 |
| 7, both batches must reach threshold | 2 | 1 |
| 8 | 3 | 1 |

Modes 9, 10 and 11 use depth two and request 2×2, 2×1 and 1×2 fragment
shading on eligible depth-tested draws with multiple color targets.
These are quality experiments. They can change pixels and shader side
effects. Keep them out of full-rate measurements and regular profiles.
The counter records dynamic rate commands, not shaded pixels. No override
is made for an explicit game rate, image or non-default combiner.

Discard the transition after each switch. Compare against mode 2 in both
orders and record thermal limits, GPU busy time, presentation intervals
and the same camera move. The wait duration is CPU time spent waiting on a
published timeline. It can overlap GPU work. Once all writers exit, use
`python3 batch_probe.py "$HOME/.cache/batch.bin" report` for a summary of
the last 16384 batches. Threshold changes alone do not separate runs in
the ring. Record them separately. Remove the probe package and mapping
after testing.

## Uniform buffer texel rows on Adreno 8xx

Run `./rebuild.sh --rows DD-Turnip-v1.5.0-source new-output-dir` for
the square-params control and a separate experimental Turnip ICD. The
driver patch also applies directly to the performance fork of Mesa at
`60a058d`. Keep the same VKD3D and Proton for both measurements.

The compute pass recognizes four rows of 4–8 buffer fetches from one
descriptor. Each row can start at a different uniform coordinate. Lanes
0–7 read the first row, 8–15 the second and so on. Extra lanes repeat
an existing coordinate. Each original result comes from a constant lane
via read_invocation. The pass runs before lowering the preamble, on the
entry block of fixed 64-invocation workgroups only. It rejects divergent
addresses, barriers, descriptor changes and results used before the last
read. The transformation can reduce texture instructions and register
pressure, but adds lane transfers. Check both costs on the target GPU.

The build runs the NIR checks in rows.c. For a hardware check, use a
Linux ARM64 build environment with Vulkan headers, GCC and glslang.

```sh
gcc -O3 -Wall -Wextra -Werror rows/bench.c -lvulkan -o bench
for w in 4 5 6 7 8; do
    python3 rows/shader.py "$w" > "rows$w.comp"
    glslangValidator -V "rows$w.comp" -o "rows$w.spv"
    spirv-val "rows$w.spv"
done
```

Copy the executable and SPIR-V to the Linux guest. Set A and B to the
absolute paths of the two ICD JSON files. Use private output directories
for each run. For example, for rows of length seven on the Adreno 840:

```sh
export DISABLE_GAMESCOPE_WSI=1 VK_LOADER_LAYERS_DISABLE='~implicit~'
export MESA_SHADER_CACHE_DISABLE=true TU_DEBUG=sysmem
run_rows() {
    VK_DRIVER_FILES="$1" VK_ICD_FILENAMES="$1" ./bench rows7.spv device 7 > "$2"
}
run_rows "$A" a1.txt
run_rows "$B" b1.txt
run_rows "$B" b2.txt
run_rows "$A" a2.txt
```

Reverse the order for the next round. Each process checks the last two
dispatches per address mask against the CPU. Require `checked=3145728 errors=0`.
Rows contain mask, pass, offset seed, start and end on CLOCK_BOOTTIME in
ns, then GPU duration in ns. Discard the first six passes per mask. Use
Perfetto power/gpu_frequency events bracketing both timestamps to reject
clock transitions or unknown frequencies. Compare medians for the same
mask, width and frequency with at least six samples per driver. Integer
test data allows exact comparisons. Real game measurements are separate
because the shader also does floating-point lighting and other work.

### A8xx vertex register pressure

Build from DD-Turnip 1.5.0 with `rebuild.sh --vertex SOURCE NEW_DIRECTORY`.
The two outputs are `square-params` and `vertex`. The candidate tries another
pre-allocation schedule for large, non-looping vertex shaders limited to
at most twelve waves. It prioritizes live range reduction and ready consumers
after the preamble. The original binning program must match byte-for-byte by
digest. The second compilation adds cold-cache cost even when rejected.

Use two private Linux guest ICD manifests, precompile the same pipeline
cache for each and supply the chosen manifest to `droiddeck-profile run`
with `--driver /absolute/guest/icd.json --close --real-frames --scene-check`.
See [the capture procedure](../pipeline.md). Compare the recorded driver
hash against the installed library. Keep the save, resolution, clock
range and capture settings constant. Inspect per-pass timings separately
from presentation rate and repeat with the order reversed before promoting.

### A8xx direct dispatch grid reuse

`turnip-grid.patch` applies to the Linux 60a058d Mesa tree with square and
indirect parameters. Experimental only. Compare clean and patched builds
with the existing grid.comp and the Adreno 840 DRM shim. Rebuild the PM4
reader using build_probe.py separately for each build before running it.
The two command-buffer structures differ. Mixing readers and libraries can
produce an empty stream.

Set DD_PACKETS=1 and DD_RECORD=1 and run `probe grid.comp.spv 0:7` for each
DD_GRID value. All cases must keep eight dispatches. Expect eight grid and
WGE writes in the control and the following counts in the patched driver.

| DD_GRID | Grid writes | Direct | Indirect |
| --- | ---: | ---: | ---: |
| same | 1 | 8 | 0 |
| mixed | 3 | 7 | 1 |
| change | 8 | 8 | 0 |
| rebind | 2 | 8 | 0 |

Use barriers/chain.c in warm mode to check dependent work and compare GPU
time by clock. The PM4 reduction alone does not establish an FPS gain.

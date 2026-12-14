# Offline vertex experiments on Turnip KGSL

The `vertex` subcommand submits a private capture to the physical Adreno GPU from an
idle DroidDeck guest. It needs no running Steam process, game, display or Android root.
It currently supports **one** 11-attribute vertex layout and shader from Ghost of Tsushima.
The device runner and matrix can be reused. A new shader requires a reviewed capture
adapter, descriptor layout, fragment inputs, hash and verification workload.

## Reuse an existing capture

Use trusted local files only. The runner executes native code and shaders. Keep snapshots,
caches and reports outside the repository in a private directory. They contain game data,
process addresses and potentially unrelated bytes within bound resource ranges.

Set `WORK` to an absolute directory, `SNAPSHOT` to the private capture directory and
`CACHE` to the game's Fossilize v6 stream. From the checkout, prepare the bundle once.

```sh
umask 077
D=tools/experiments/gpu_replay
mkdir -m 700 "$WORK"
python3 "$D/extract.py" "$CACHE" "$WORK/vs.spv"
python3 "$D/pack.py" "$SNAPSHOT" "$WORK/draws.bin"
docker run --rm --platform linux/arm64 -v "$PWD/$D:/src:ro" -v "$WORK:/work" ubuntu:24.04 \
  bash -ec 'apt-get update && apt-get install -y g++ libvulkan-dev glslang-tools spirv-tools && bash /src/build.sh /work'
cp "$D/cases.json" "$WORK/cases.json"
```

The complete example expects two optional Linux AArch64 Turnip libraries next to
`cases.json`. With the same Mesa source and build flags as the control, apply
`../vkd3d-turnip/ir3-vertex.patch` for `ir3.so`. Apply `ir3-defer.patch` on top for
`defer.so`. This second scoring rule favors consumers with pending inputs and
penalizes instructions IR3 would defer. The existing selection guard still applies.
For a smoke test without rebuilding Mesa, omit the two library rows.

```sh
export ANDROID_SERIAL=HA2PLGSY DROIDDECK_PACKAGE=com.danielg.droiddeck
tools/droiddeck-profile vertex "$WORK" --driver /root/.cache/dd-performance-1080/icd.json \
  --cases "$WORK/cases.json" --repeat 192 --mrt --loops 48 --clock-seconds 75 \
  --tp "$TRACE_PROCESSOR" --out "$WORK/run-01"
```

The control ICD must already exist inside the guest. Each case uses its own process.
The first row must use the original shader and driver with unmerged streams. Modes
`sysmem`, `gmem` and `""` request system memory, tile memory and driver selection.
Paths resolve relative to the matrix. A shader row substitutes the supplied SPIR-V.
The example applies SPIRV-Tools to VKD3D output offline. It does not change VKD3D itself.
A merge row shares vertex bindings only when address deltas and strides match in all draws.

Use 8–2000 iterations per process, 1–512 cases. Above 32 cases the host starts another
batch with the same control for each 31 candidates. Each batch has a fresh result directory,
an independent trace window and a new IDLE check. Check device storage before staging many
libraries. Each batch must fit the controller's 600 s native command limit.

## Interpret the results

- `plan.json` records order and file hashes. `runs.json` contains raw output. `summary.json`
  requires a successful return, the original control VS machine-code hash, the requested
  render mode for forced cases, live pipeline counters and matching color readback before
  and after every run. Turnip CSV probes run separately from timed submissions. Confirm
  candidate binary changes in `probes` before attributing a difference to a compiler change.
- GPU timestamps surround rendering. Each sample includes a queue submit and wait in its
  outer BOOTTIME window. They are outside the GPU timestamp delta. The first quarter of
  iterations, capped at 64, is excluded. Median and p95 cover unfiltered clocks.
- With Perfetto, inspect `byClock.medianDeltaPctForwardReverse`. Negative values mean lower
  GPU time. Each direction uses its own control. Every row requires 20 samples per direction
  and case at the same GPU frequency, with the entire submission inside two frequency events
  and a 1 µs margin. An empty object means insufficient coverage. Check raw counts and thermal
  conditions. Clock matching alone does not control bandwidth or remove order effects.
- Default rendering uses one RGBA8 target and a diagnostic fragment shader. `--mrt` adds
  the other four color formats and D32S8, seeds depth from the captured geometry once,
  tests equal depth and loads the attachments on timed passes. Verification clears colors
  and hashes all output colors. It does not verify the game's fragment shader or depth contents.
- Default `--loops 1` draws the captured sequence once per pass. More loops repeat identical
  geometry and overdraw (maximum 78 loops and 256 draws per pass). This is a synthetic
  stress test. The automatic mode reuses the recorded command buffer, so it cannot measure
  autotuner convergence across frames. Use a real game trace for promotion decisions.

## Acquire another sample of the supported shader

Use an isolated build of Mesa 60a058dc1f86150f631b2fee97673e63ab0a4c2b with
`turnip-capture.patch` applied to the source before compiling Turnip for KGSL.
Use a separate guest ICD pointing at that library. Enable the capture only for the
measurement session. With the controller targeting the intended package and serial,
first save the current environment. Replace the example directory and ICD with your own.

```sh
tools/droiddeckctl env list
tools/droiddeckctl native -- /bin/mkdir -m 700 /root/.cache/dd-private-sample
tools/droiddeckctl env set DD_DRAW_CAPTURE=/root/.cache/dd-private-sample \
  DD_VK_DRIVER=/root/.cache/dd-probe/icd.json VK_DRIVER_FILES=/root/.cache/dd-probe/icd.json \
  VK_ICD_FILENAMES=/root/.cache/dd-probe/icd.json
```

Launch the game once and enter gameplay. Arm a single capture with
`tools/droiddeckctl native -- /usr/bin/touch /root/.cache/dd-private-sample/arm`.
The first matching indexed draw consumes the trigger. Recording stops when the driver's
frame counter changes or the capture limits are reached. Quit the game normally, stop the
session, verify IDLE and compare the environment with the saved values. Export the private
directory to the host and verify its checksum before removing the temporary capture and ICD.
The packer rejects partial records, mixed frames, invalid indices and missing buffers.

The patch reads mapped BOs at command recording time. It can miss later CPU writes and
GPU-produced data. Repeated address/length pairs share their first snapshot. The adapter
rebases the index buffer, maps the ten vertex resources into a small descriptor table and
updates three push constants. It preserves the original vertex SPIR-V. The fragment inputs
and nonempty placeholder descriptor sets keep Turnip from moving arithmetic into the vertex
stage or compacting set 2. The trace hash check catches changes in this behavior.

## Host screening and transfer checks

```sh
tools/droiddeck-profile sweep "$WORK/vs.spv" --count 30 --jobs 10 --out "$WORK/host-01"
tools/droiddeck-profile transfer "$WORK/run-01/summary.json" --khz 1200000 \
  --repeat-control auto --log control="$LOGS/b0-vs.log" \
  --log IR3="$LOGS/b59-vs.log" --log IR3-defer="$LOGS/b97-vs.log"
```

`sweep` runs SPIRV-Tools on the host and never opens ADB. Supply `--tools` to pin the
NDK shader-tools directory. Case IDs 1–127 are bit masks over the ordered passes in
`sweep.py`, followed by ID compaction. Up to 32 workers run isolated subprocesses.
Every candidate must pass spirv-val. Distinct files by SHA-256 enter `cases.json`
for manual selection. Equivalent code can still have different SPIR-V bytes. Validation
does not establish visual equivalence. Neither byte size nor compilation time ranks speed.

`transfer` checks existing offline IR3 Fossilize logs with DDIR records against a clocked
device replay. It matches the captured source and observed VS binary exactly. The extra
reference row must reproduce the binary, mode and invocation counts. The reference and
each candidate need the same stream count, mode, counters and at least 20 measured samples
at the requested clock in both directions. The score adds instruction count and estimated
SS/SY stalls, following the original scheduling experiment. Its percentage change is a
static compiler diagnostic. `beatsRepeatBothWays` requires both directions to beat the
baseline and its repeat. That flag alone does not establish statistical significance or
predict game performance. A separate in-game measurement remains necessary.

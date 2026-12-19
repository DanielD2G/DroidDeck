# Calibrating the in-game GPU test

This is an optional Linux ARM64 Vulkan layer for the private DroidDeck lab. It is
not packaged with the app. Use one fixed camera, native backbuffer and output,
no upscaling, VSync, frame generation or FPS cap. Verify game settings in its
log and disable the DroidDeck limiter and generator separately. Record the
previous settings and the initial session environment. Keep traces, generated
binaries, screenshots and logs private.

## Setup

Run `bash build.sh "$out"` with an existing private output directory on
Linux ARM64 with Vulkan headers. For cross-compilation set LLVM to the
directory containing clang and lld, SYSROOT to a Linux ARM64 glibc tree and
VULKAN_HEADERS to the directory containing vulkan/. The Android app runs the
layer inside its Linux guest. Copy the three outputs to a new private guest
directory under /root/.cache, check hashes, then use DroidDeck's native runner
to run `python3 smoke.py 0 64 128 0` there with the same ICD as the game.
This creates a four-byte little-endian control file and leaves A active.
A standalone pulse is only a functional check. Frequency and cost can differ
substantially in the game.

When IDLE with no pending overrides, stage the following for one Steam session.
Here `root` is the absolute private guest directory. Set DROIDDECK_PACKAGE
for the build in use. Launch a local game normally and get its guest PID
from the visible game window with `droiddeckctl focus`. Check that the game
uses vkd3d and a single presenting graphics queue in family zero.

```sh
tools/droiddeckctl --serial "$serial" env set VK_ADD_LAYER_PATH="$root" \
    VK_INSTANCE_LAYERS=VK_LAYER_DD_calibration DD_CALIBRATION_DIR="$root"
```

## One run

Run these from this directory in bash, using fresh private host paths.
The pilot sizes the pulse to about 1 ms. Check the last median in nanoseconds
before choosing units. Use the verified size in the same scene.

```bash
args=(--serial "$serial" --pid "$pid" --app "$app" --root "$root")
python3 capture.py "$pilot" "${args[@]}" --units 0
python3 capture.py "$out" "${args[@]}" --units "$units" --order AAAAABBABAAB
python3 report.py "$out" --tp "$trace_processor_shell" > "$out/report.json"
python3 decision.py "$out/report.json" --khz 902000
```

Each block lasts 10 s by default. Ignore the first 1.5 s and last 0.5 s.
The cue is a four-byte control write inside the guest. Verify its effect from
the logged mode on each submit. The capture reads Android presentation
intervals on CLOCK_MONOTONIC and Perfetto, VM counters and submission times on
CLOCK_BOOTTIME. Include only complete display intervals, and only GPU clock
spans enclosed by two trace events. Unknown residency does not count towards
the threshold. VM counters cover the whole device. No per-frame attribution to
a specific app or GPU operation follows from them.

- A submits timestamps and barriers without a fill.
- B adds a private fill in units of 128 KiB. D doubles the units.
- C logs the call but skips the entire extra GPU submission.
- AAAA estimates drift. ABBA and BAAB estimate B minus A with opposite orders.
  Substitute C or D for B to measure submission bias or dose response.
  C still pays the CPU hook and logging overhead.
- The probe submits just before presentation on the presenting queue. It does
  not wait on the game's presentation semaphores. The GPU may overlap other
  queues. A memory fill cannot predict the effect of a shader or a CPU change.

Use successive non-overlapping reports in chronological order as arguments to
decision.py. A report may contain up to four quartets. Alternate directions
and interleave contrasts. Check the scene at the start and end, temperature,
CPU limits and the GPU clock trace before drawing conclusions.
A quartet needs 98% at the selected clock in **every** block. Do not pool
sessions. The provisional Student intervals assume independent quartet
contrasts. With fewer than eight valid quartets per B or C comparison, or only
one orientation, report exploratory results only. Require the 95% interval
for C minus A inside ±0.3 ms to claim equivalence, and a positive lower bound
for B minus A to confirm detection. Check the actual GPU costs before
interpreting the nominal 1 ms and double-dose checks. Four valid D quartets
allow a descriptive ±0.5 ms tolerance on the departure from doubling.
This is a sensitivity test. Confirm actual performance changes separately
with the layer removed, then measure sustained cadence at the target cap.

The guest resets the control to A in a finally block. If a command is
interrupted, check whether the schedule is still running before writing the
control or retrying. A value of 0xffffffff suspends logging and submissions.
Restore the previous app settings before quitting the game. Stop Steam, verify
IDLE and the original environment, then remove only the dedicated guest files.

## Short candidate screen

`--order AXXAABBAXAAX --seconds 10` is reserved for a driver with a live
switch and independent GPU timestamps for a real game pass. This requires
an adapter in that experimental driver. The production ICD does not implement
this interface. Do not use pulse durations as a substitute for pass timings.

The adapter reads a separate four-byte little-endian `candidate` file
(initially zero) in the private directory. It applies 0 (control) or 1
(candidate) at the pass boundary. In `pass-<pid>.csv` it appends one
`submissionBootNs,appliedBit,gpuDurationNs` record per completed measurement
of the **same** pass. Only use clocks synchronized to Android BOOTTIME.
The guest requires 16 or more samples and checks the applied bit throughout
each retained window. A and X receive identical empty calibration submissions.
The outer quartets compare X with A. The middle quartet checks that adding
1 ms is still detectable. A new shader, image layout or executable cannot be
swapped this way without a specific implementation.

Start at or below 41.5 °C. The host checks the temperature at quartet
boundaries and stops scheduling additional work at 45 °C or a thermal alert.
The game stays open. These are provisional experimental limits. Control the
scene separately and close the game if it is heating up. Reject any quartet
with more than 1 ms drift between repeats. Require 0.93–1.07 ms added on
GPU and 0.9–1.6 ms on screen. A result of `retest` needs at least 0.75 ms
saved on screen in both directions, agreement within 0.5 ms, and a faster
measured pass in both. Retry an inconclusive run once after cooling. A
`below-resolution` verdict means no detectable win in this short screen.
These rules prioritize candidates for a separate in-game confirmation.

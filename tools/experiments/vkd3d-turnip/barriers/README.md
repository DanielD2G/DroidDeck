# Scoped synchronization on Turnip

The two experiments can be built separately. Neither is part of the default
DroidDeck runtime.

## VKD3D

Use the same vkd3d-proton checkout and inputs as the whole-batch experiment.
From the DroidDeck checkout run

```sh
bash tools/experiments/vkd3d-turnip/rebuild.sh --scoped "$VKD3D" "$PROTON" "$NEW_OUTPUT" "$I386"
```

Both packages include 0005. The candidate changes a single eligible legacy
buffer transition or named UAV barrier on Turnip with sparse aliasing enabled.
It keeps the Vulkan stage and access masks, and supplies a buffer range or all
color subresources. A null UAV, pending UAV clear, split, multi-barrier call,
reserved resource or unsupported access retains the original path. The descriptor
QA build and skip-driver-workarounds setting disable this experiment.

## Turnip

Use separate builds of the Linux driver at the same revision. Start both with
the Linux patches, ir3-strided.patch and ir3-hoist.patch as in rebuild.sh
--hoist. Apply cche.patch only to the second build from the root of Mesa.
Use the same compiler and options for both. Do not add a replay shim or peer
queue. The experimental A8xx change reuses the WFI right before the CCHE
invalidate register write. WAIT_FOR_ME, memory writes that require waiting,
and subpass slice fences keep their original paths. UCHE and UBWC cache
maintenance are unchanged.

## Correctness and timing

Build from this directory on Linux with Vulkan 1.3 headers, the loader,
glslang and SPIR-V Tools. Select a single physical device. Only the software
check should run with validation enabled.

```sh
out=$(mktemp -d)
glslangValidator -V chain.comp -o "$out/chain.spv"
spirv-val "$out/chain.spv"
cc -O2 -Wall -Wextra -Werror chain.c -lvulkan -o "$out/chain"
VK_DRIVER_FILES=/path/to/lvp_icd.json \
VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation \
VK_LAYER_ENABLES=VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT \
    "$out/chain" "$out/chain.spv" software
```

Each step reads one half of a buffer in reverse order and adds a step-dependent
integer into the other half. Consecutive steps depend on the previous writes
and reuse the previous input. A final global barrier covers the next submission
and host readback. Software mode checks both halves after every submission.
Device mode checks both halves after the first and last two submissions per
size. Both modes should report 2376192 checked words and zero errors.

In device mode the executable requires the Adreno device ID used by this lab
and enables sparse binding and aliasing. The test buffer itself is ordinary.
Run the two ICDs in separate processes in A/B/B/A order with the same
environment and capture GPU frequency over the measurement intervals. With
the executable, SPIR-V and ICD already available inside the guest, run from
the repository root for each driver, replacing the paths and output name.

```sh
tools/droiddeckctl --serial "$SERIAL" native --timeout 26 \
    --env XDG_RUNTIME_DIR="$LAB" --env MESA_SHADER_CACHE_DISABLE=true \
    --env TU_DEBUG=sysmem --env VK_DRIVER_FILES="$LAB/base.json" \
    --env VK_ICD_FILENAMES="$LAB/base.json" \
    -- "$LAB/chain" "$LAB/chain.spv" device > "$OUT/base1.json"
python3 -B tools/experiments/vkd3d-turnip/barriers/timings.py "$OUT/base1.json"
```

Each size alternates global and buffer dependencies, reversing order each pair.
Discard 16 warmup pairs and report 64 pairs per size. Times are in microseconds
for 256 dispatches. saved_ns is the median paired difference divided by the
255 dependencies that change. It includes effects on the rest of the chain.
The result does not measure a single hardware instruction or a game frame.
The test exercises the Vulkan paths directly and cannot measure VKD3D hit
rates, image correctness or actual in-game performance.

For the second comparison append `warm` to the guest command after `device`.
For sizes under 4096 groups, each submission performs 48 extra unmeasured
dispatches of 4096 groups. Reversing twice with zero increment preserves the
input. A bottom-of-pipe timestamp and an execution dependency separate the
two parts. Confirm the actual clock with Perfetto for each size. Software
validation accepts the same option and uses two extra steps.

A separate diagnostic on this buffer-only workload can isolate the cost of
the UBWC image workaround by setting `FD_DEV_FEATURES=ubwc_coherency_quirk=0`
for the probe process alone. The program creates no images. Never use this
override for the game or any process that may use compressed images.

To keep only complete pairs at one clock, store each Perfetto trace with the
same stem as the native result and the extension .pftrace. Record the
power/gpu_frequency event. Check tracing errors before using the result.

```sh
python3 -B timings.py --processor "$TRACE_PROCESSOR" --khz 902000 "$OUT/base1.json"
```

The analysis requires a continuous gpufreq track covering both submissions
from the first host timestamp to the last. Missing, trailing or mixed clocks
exclude that pair. The start and end fields retain the full post-warmup window.
A null median indicates that no pairs qualified.

## Empty sysmem resolves

Apply `resolve.patch` to a second copy of the Linux Turnip square-params
build. Keep a binary before applying `resolve-switch.patch` on top for the
third build. The latter enables a lab-only control, `keep_empty_resolve`.
With sysmem enabled, setting that flag restores the original cache maintenance
and idle wait even when no resolve destination is bound. A fresh recording of a
command buffer observes the change. Submitted commands are unaffected.
The instrumented binary logs one of every 2048 empty cases per mode.

Use the same Mesa revision, ABI and flags for all three libraries. The build
directory must contain compile_commands.json and the Freedreno DRM shim.
Run the following from this directory on Linux ARM64 with Vulkan headers and
the loader installed. The output directory must be new.

```sh
python3 resolve_pm4.py "$BUILD" "$BASE_SO" "$SKIP_SO" "$SWITCH_SO" "$NEW_OUTPUT"
```

The probe records four independent dynamic rendering passes using different
array layers. Compare the command counts for depth alone, one color, five
colors, a color resolve, a color resolve after an unused slot, and a depth
resolve. Expect one fewer color clean, invalidation and WFI per empty pass,
with all four CP_BLIT commands retained in each case with a real resolve.
This inspects the top-level command stream only.

For the physical test, build without DD_INSPECT. Point VK_DRIVER_FILES at the
test ICD, select one GPU, disable implicit layers and leave TU_DEBUG_FILE
unset in the probe process. Run all six cases on both paths.

```sh
set -e
cc -std=c11 -O2 -Wall -Wextra -Werror resolve.c -lvulkan -o "$NEW_OUTPUT/pixels"
for flags in sysmem,keep_empty_resolve sysmem; do
    for mode in depth0 color1 color5 msaa hole depth; do
        TU_DEBUG="$flags" "$NEW_OUTPUT/pixels" "$mode"
    done
done
```

A successful run checks 655360 pixels per path against layer- and slot-specific
signals. Verify the driver and selected device in the logs. For a game test,
use the instrumented ICD and the same cache for all passes. Require observed
control and skip markers in the game process before timing each mode.

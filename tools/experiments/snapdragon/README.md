# Snapdragon 2× and the local frame limit

The Adreno option in the in-game Frame generation page inserts a midpoint
between consecutive real frames. The first real frame seeds history. Each
following frame B supplies an optical-flow pair with the previous frame A.
The layer displays A, then the midpoint, then B. The Android Vulkan driver
runs two VK_NV_optical_flow sessions independently of the Linux game's ICD.
DroidDeck implements reconstruction. No proprietary AFME version is assumed.

At 1080p, both color images stay at full resolution. The motion estimator
uses 960×544 luma images and two 120×68 vector fields. A 480×272 pass checks
the projected endpoints in both fields and scores the luma match. The final
pass checks color agreement and stationary detail per pixel. These checks
can miss translucent UI and thin geometry. There is no game-provided depth,
motion or UI mask. A scene cut holds A for the extra refresh interval.
A busy GPU or a missing output buffer skips the midpoint. An incompatible
driver falls back to real frames.

The output log reports `AHB storage` or `copy` for the first midpoint. Direct
output requires a compatible import, matching buffer usage and storage format
support. Each pool entry can independently fall back to a private output and
a transfer. Both routes keep the two color snapshots and release the producer
on the first fence. The initial history seed needs no output allocation.

At 30 FPS, placing B after its midpoint schedules B about 16.7 ms later
than placing B first. The pacing logic can also reserve one panel refresh
for GPU work. Measure input latency separately from presentation cadence.
With a local cap, a real frame can start composition on arrival after its
deadline if the current refresh still has more than 1 ms left. An early frame
stays queued for the normal tick. The compositor rechecks the deadline when
the idle callback runs.

The engine requires a compatible Qualcomm driver, SDR, a fullscreen game
layer, Zero-copy presentation and enough panel refreshes. The game renders its
own frames. The extra pictures have no new simulation or input and may show
artifacts around moving edges, HUD elements, occlusions and camera cuts.
Keep the game's own frame generation off for this test.

Set **Performance → Frame limit** inside DroidDeck. The slider counts real
frames. Its Steam setting is shared by Steam sessions and persists on restart.
A separate limit already enabled in Steam or the game can still throttle the
producer. Disable those limits when measuring this one. The engine choice can
be overridden for the focused title. At 30 FPS on a 120 Hz display, expect
four refreshes per native image and two per image with 2×. A game that misses
its budget will still miss deadlines. A display without a matching multiple
cannot show all pictures for equal numbers of refreshes.

## Build the shaders

Run from the repository root with NDK set to the pinned Android NDK.
On Linux replace darwin-x86_64 with linux-x86_64.

```sh
set -eu
src=app/src/main/cpp/waylandcomp/src
tmp=$(mktemp -d)
for stage in luma cut resolve interpolate; do
    "$NDK/shader-tools/darwin-x86_64/glslc" -O -mfmt=c \
        "$src/snapdragon_$stage.comp" -o "$tmp/snapdragon_$stage.inc"
done
```

## Reconstruction replay on the host

Set VULKAN_LIBRARY to a Vulkan loader or a SwiftShader library exporting
vkGetInstanceProcAddr. These tests supply known forward and reverse vectors,
independently of Adreno motion estimation. The replay runs the production
cut, resolve and interpolate shaders. It checks the foreground mask across
the full output, including horizontal and vertical movement, independently
moving foreground, four-pixel light and dark overlays, and verifies the
scene-cut flag and exact fallback colors for a cut and invalid vectors.

```sh
inc="$NDK/toolchains/llvm/prebuilt/darwin-x86_64/sysroot/usr/include"
ln -s "$inc/vulkan" "$tmp/vulkan"
ln -s "$inc/vk_video" "$tmp/vk_video"
clang++ -std=c++20 -O2 -Wall -Werror -I"$tmp" tools/experiments/snapdragon/replay.cpp -ldl -o "$tmp/replay"
"$tmp/replay" "$VULKAN_LIBRARY"
```

## Hardware probe

Select the target using ANDROID_SERIAL. This probe exercises both optical
flow sessions and the actual Android hardware buffers.

```sh
"$NDK/toolchains/llvm/prebuilt/darwin-x86_64/bin/aarch64-linux-android29-clang++" \
    -std=c++20 -O2 -Wall -Werror -I"$src" -I"$tmp" "$src/snapdragon_fg.cpp" \
    tools/experiments/snapdragon/probe.cpp -lvulkan -landroid -static-libstdc++ -o "$tmp/probe"
remote=/data/local/tmp/dd-snapdragon-$$
adb push "$tmp/probe" "$remote"
trap 'adb shell rm -f "$remote"' EXIT
adb shell "$remote"
```

Exit 2 means the capability check failed. The probe asserts static RGBA
preservation and a midpoint translation near 8 pixels from two frames
at 0 and 16 pixels. It checks two levels of detail and waits for both GPU
fences. A textured foreground shifts 32 pixels over a static background
with a fixed dark stripe on top. The stripe must survive and the foreground
mask must beat repeating an endpoint. The 60-frame timing excludes the game
and display.

## Reproduce in a running game

Use the package and serial of the installation under test. Enter gameplay,
check the game's internal resolution and swapchain, and use the same save,
viewpoint, display mode and graphics settings on each pass.

```sh
ctl() { tools/droiddeckctl --serial "$ANDROID_SERIAL" "$@"; }
ctl settings set 'Frame limit' 30
ctl drawer open framegen
ctl settings set --here --tag setting-frame-generation-engine Off
ctl drawer close
ctl wait frames --count 100 --timeout 12
ctl pacing --seconds 30 --target-fps 30 --present-series > native.json &
capture=$!
ctl input stick right 0.56 0 --hold 1800
ctl input stick right -0.56 0 --hold 1800
wait "$capture"
ctl drawer open framegen
ctl settings set --here --tag setting-frame-generation-engine Adreno
ctl drawer close
ctl wait frames --count 100 --timeout 12
ctl pacing --seconds 30 --target-fps 60 --present-series > generated.json &
capture=$!
ctl input stick right 0.56 0 --hold 1800
ctl input stick right -0.56 0 --hold 1800
wait "$capture"
jq '.sampledPresents | del(.intervalsNs)' native.json generated.json
```

Check historyGaps and refreshPeriodsNs before interpreting the series.
The sampled game layer includes generated images. Compare its distribution with
DroidDeckWayland's real scene count, including short intervals after a missed
deadline. A Vulkan submission time measures CPU work. It cannot establish GPU
completion, input-to-photon latency or the game's real rendering rate.

For visual validation, check high-contrast silhouettes against moving foliage,
stationary subtitles and HUD, direction changes and hard cuts. Inspect
consecutive real and generated images. A cadence pass alone does not
establish image quality.

## Historical Lenovo TB323FU observation with the retired extrapolator

These results apply to commit `9f5485d74`. They predate bidirectional
interpolation. No new device timings have been collected for this path.

On 2026-12-14 Ghost of Tsushima reported a 1920×1080 game resolution and
backbuffer, Lowest preset, VSync off, no upscaler, no dynamic resolution and
no in-game generation. The two 30-second captures used the same coastal save
on the 120 Hz panel with a short right-stick sweep in both directions. The
game was capped at 30 through DroidDeck. SurfaceFlinger returned contiguous
series. The tolerance for a matching interval was ±1 ms.

| Display path | Presentations/s | Matches | Early | Late | p95 | p99 | Longest |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Native | 29.90 | 890/898 | 0 | 8 | 33.335 ms | 33.336 ms | 58.337 ms |
| Adreno 2× | 58.83 | 1722/1766 | 9 | 35 | 16.668 ms | 33.335 ms | 50.003 ms |

The second capture ran after the first. Battery temperatures at the end of
the captures were 41.1 and 42.1 °C. The generated path reserves one panel
refresh at the start of a paced sequence when at least three refreshes fit
per source frame. That margin can add 8.33 ms at 120 Hz. The measurements
cover this scene and do not establish sustained performance in combat.

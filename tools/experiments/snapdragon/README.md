# Snapdragon 2× and the local frame limit

The Adreno option in the in-game Frame generation page predicts one extra
image from the previous and current real frames. It uses the Android Vulkan
driver's optical flow queue independently of the Linux game's ICD. This is
DroidDeck extrapolation using VK_NV_optical_flow. No proprietary AFME version
is assumed. The GLES extrapolation path on the test tablet returned incorrect
colors even for a stationary image.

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

## Hardware probe

From the repository root on macOS with the pinned Android NDK, select the
target tablet using ANDROID_SERIAL and set NDK to the NDK directory. On Linux
replace darwin-x86_64 with linux-x86_64.

```sh
set -eu
src=app/src/main/cpp/waylandcomp/src
tmp=$(mktemp -d)
for stage in luma predict; do
    "$NDK/shader-tools/darwin-x86_64/glslc" -O -mfmt=c \
        "$src/snapdragon_$stage.comp" -o "$tmp/snapdragon_$stage.inc"
done
"$NDK/toolchains/llvm/prebuilt/darwin-x86_64/bin/aarch64-linux-android29-clang++" \
    -std=c++20 -O2 -Wall -Werror -I"$src" -I"$tmp" "$src/snapdragon_fg.cpp" \
    tools/experiments/snapdragon/probe.cpp -lvulkan -landroid -static-libstdc++ -o "$tmp/probe"
remote=/data/local/tmp/dd-snapdragon-$$
adb push "$tmp/probe" "$remote"
trap 'adb shell rm -f "$remote"' EXIT
adb shell "$remote"
```

Exit 2 means the capability check failed. The probe asserts static RGBA
preservation and an extrapolated translation near 24 pixels from two frames
at 0 and 16 pixels. It checks two levels of detail and waits for both GPU
fences. Its 60-frame timing excludes the game and display.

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
The sampled game layer includes predictions. Compare its distribution with
DroidDeckWayland's real scene count, including short intervals after a missed
deadline. A Vulkan submission time measures CPU work. It cannot establish GPU
completion, input-to-photon latency or the game's real rendering rate.

## Lenovo TB323FU observation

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

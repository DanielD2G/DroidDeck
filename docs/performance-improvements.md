# Performance improvements

Use the `performance-improvements` branch in each DanielD2G fork. Each component
has its own history. Checking out this DroidDeck branch alone does not install
the experimental drivers or rebuild the other repositories.

## Source map

The December 14, 2026 measurements use DroidDeck based on `f8c0639cc`.
The component forks contain the integration changes first, followed by the
optimization. Use the linked commits to inspect the exact sources.

| Fork | Base | Revision and purpose |
| --- | --- | --- |
| [DroidDeck](https://github.com/DanielD2G/DroidDeck/tree/performance-improvements) | `f8c0639cc` | Launcher, shader preparation, Wayland compositor, core placement, memory pressure and experiment tooling |
| [DroidDeck-Proton](https://github.com/DanielD2G/DroidDeck-Proton/tree/performance-improvements) | `eeeb222d` | [b1ffec60](https://github.com/DanielD2G/DroidDeck-Proton/commit/b1ffec60acdbc2e6654eb150a3594c28a79acd57) carries the VKD3D patch in the build recipe |
| [vkd3d-proton](https://github.com/DanielD2G/vkd3d-proton/tree/performance-improvements) | `cae8353` | [5118d04](https://github.com/DanielD2G/vkd3d-proton/commit/5118d046d0d72a610d3f5579025ebdd06d030aee) interleaves whole DIRECT batches on shared Turnip queues |
| [mesa](https://github.com/DanielD2G/mesa/tree/performance-improvements) | `34f66dd5a0` | [60a058d](https://github.com/DanielD2G/mesa/commit/60a058dc1f86150f631b2fee97673e63ab0a4c2b) contains the Linux DD-Turnip 1.5.0 integration and square-params changes |
| [FEX](https://github.com/DanielD2G/FEX/tree/performance-improvements) | `8d41b19f6` | [a5d26ea](https://github.com/DanielD2G/FEX/commit/a5d26ea68aba1ce9754031a20b8c5203c7139759) contains the separate [scalar AFP experiment](../tools/experiments/fex-afp/README.md) |
| [gamescope](https://github.com/DanielD2G/gamescope/tree/performance-improvements) | `8f212644` | [83c9f9e](https://github.com/DanielD2G/gamescope/commit/83c9f9ee4abcfde4cbcec29eafb08acccf0042b9) includes the optional direct Wayland path after the DroidDeck patch series |

## Reproducing the graphics experiment

The [experiment guide](../tools/experiments/vkd3d-turnip/README.md) describes
the builds and required toolchains. Use an unmodified recursive VKD3D checkout
at the base above for `rebuild.sh --interleave`. The script applies the Proton
recipe, including patch 0005, itself. Applying the series twice will fail.
For `--square-params` start with the [DD-Turnip 1.5.0 source distribution](https://github.com/Droid-Deck/Drivers-CI/releases/tag/DD-Turnip-v1.5.0).
The Mesa fork uses the same Git commit from the sailfishos-mirror/mesa mirror.
The FEX and Gamescope experiments were evaluated independently.

On the Adreno 840 test tablet the selected combination used the following
artifacts. The APK is a lab build with staged components, not a release built
from the entire branch.

| Artifact | SHA-256 |
| --- | --- |
| Lab APK | `0b2691f004b6d04ce5b662c334154e28f39d8f4c427eb7af8aae0e0dad224d29` |
| Linux Turnip ICD | `6bf35ec5d11bb3f7bef775b16e4331e8ea92fc78f3a4250faebf4535fead45dd` |
| VKD3D WCP | `21d5f25d39b6245174c4cacfdfcb9421f1617a1ade8a1474697686bea23329ff` |

The best two camera passes in Ghost of Tsushima at 1920×1080 averaged 29.485 FPS.
Only 198 of 945 rolling 60-frame windows stayed within 1 ms of the target on
every frame. Frame generation, dynamic resolution and upscaling were disabled.
The later [empty resolve trial](../tools/experiments/vkd3d-turnip/barriers/README.md)
stayed within repeat variation. Its patches are available for testing here and
are excluded from the selected ICD. See [presentation measurements](agent-control.md)
for the four-run comparison.

## Keeping the forks aligned

For each performance change, update the affected source fork and its packaging
patch together. Record the new base, tested commit and measurements here when
selecting a new combination. Keep unrelated local edits, device data, game
assets, binaries and credentials outside the commits. Run the affected tests
before publishing. Use the personal fork remote and compare the published SHA
with the local commit in each changed repository.

```sh
git remote get-url --push fork
git status --short --branch
git diff --cached --check
git rev-parse refs/heads/performance-improvements
git ls-remote --heads fork refs/heads/performance-improvements
```

## Display timing and input

The Steam session's frame limit is now local to DroidDeck. For the hardware
probe, limits and a paired SurfaceFlinger capture, see the
[Snapdragon 2× experiment](../tools/experiments/snapdragon/README.md).
Low latency mode allows continuous stick and trigger reports into the shared
controller ring every millisecond. Normal mode keeps the four-millisecond
interval. Buttons and transitions back to rest are delivered immediately.
Physical controller polling and the game's own input loop remain independent.

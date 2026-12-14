# FEX ARM64EC scalar merge experiment

This directory is independent of the APK. The patch is for FEX 8d41b19f6 with
DroidDeck-Proton's patched nightly recipe. It does not select any game.

When AFP is enabled, the scalar AArch64 arithmetic instructions tested here
preserve the high lanes of their first source under FPCR.NEP. For a 128-bit
operation whose destination is its second source, that lets the emitter
write directly to the destination. Comparisons, unary instructions, FMA,
256-bit operations and machines without AFP keep the original paths.

## Rebuild

Use a Linux ARM64 Docker engine and a host with git, tar, shasum, zstd, Python 3
and the Android NDK. The Proton checkout must contain the git objects for
948c77b35, FEX 8d41b19f6 and its pinned submodules. The components checkout used
here was 383bab32a22767b9048c7185278ac653ea3b58aa. The script verifies the
nightly fixup and exports to a new directory without changing either checkout.

```sh
cd tools/experiments/fex-afp
bash rebuild.sh "$NEW_STAGE" "$PROTON" "$COMPONENTS"
python3 package.py "$ORIGINAL_NIGHTLY_WCP" "$NEW_STAGE"
"$NDK_CLANG_AARCH64" -O2 -Wall -Werror lanes.c -o "$NEW_STAGE/lanes"
```

Run lanes on each available core. An unsupported CPU exits with 2. A mismatch
exits with 1. Check both FP widths and record CNTFRQ_EL0. Only the ARM64EC DLL
changes between the two WCP packages. The pinned original WCP supplies its
three companion libraries. These are local experiments.

## Verification

Use a private Wine tree and scratch prefix with FEX_DISKCACHE=0. Wait for the
private wineserver to exit before changing the DLL in both the copy of Wine
and its private prefix. Run scalar.exe on the same core for stock, base, afp,
afp, base, stock. Each run checks 98,304 cases and prints nine timings in ns
per guest operation for four independent chains of VADDSS and VMULSS. Check
the digest against stock. This is a throughput test of the affected pattern,
and cannot predict a frame rate.

For gameplay, select one WCP at a time through Components. Verify desired.tsv,
the installed DLL hash, the live SHMStats header and the actual process
environment. The two builds share a FEX version, so disable FEX_DISKCACHE for
both runs. Keep the GPU driver and shader caches unchanged. Capture the same
camera movement with droiddeckctl pacing --sample-presents, verify refresh
rate, native backbuffer, scene and temperature, then restore the original
package. Lighting and streaming can vary even after loading the same save.

Use two copies of the running process's fex-PID-stats mapping, taken before
and after the movement. Never compare snapshots from different processes.
For separate diagnostics, collect a ten-second Perfetto sched/freq trace with
the camera still. Keep system traces private. Export only the aggregate.

```sh
python3 ../fex_stats.py before.stats after.stats --cntfrq 19200000
trace_processor_shell -q ../vkd3d_handoff.sql sched.pftrace
```

The frequency above was measured on the Legion. The JIT counter includes
lookups and synchronization within CompileBlock. It does not measure execution
of already translated game code. SHMStats totals can overlap across threads.
The SQL query uses the consumer thread names observed in Ghost of Tsushima.
Adapt those names for a different engine. CPU 6 and above are the fast cluster
on this tablet. Verify that topology before interpreting cpu6plus_ms. The
query only measures complete main-thread scheduler intervals, bounded by
wakeups, separately from displayed frame times.

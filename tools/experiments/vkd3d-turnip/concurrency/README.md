# Measuring Vulkan queue concurrency

This Linux test measures how long a GPU takes to finish a pair of independent
jobs. The first draws a full screen triangle into a 1920×1080 RGBA32_UINT
image. Each fragment performs 128 rounds of eight FP32 vector FMAs. The second
runs five dependent read/modify/write passes over a separate storage buffer.
The test checks all 16,588,800 words of the two final outputs against integer
references. The input pattern keeps the FP32 calculations exactly representable.

## Build and check

Run from this directory with Vulkan 1.3 headers, a C compiler, glslang,
SPIR-V Tools and a Vulkan loader. Keep generated files outside the checkout.
Select one ICD and one visible physical device. The software check needs a CPU
implementation such as lavapipe.

```sh
out=$(mktemp -d)
for stage in vert frag comp
do
    glslangValidator --target-env vulkan1.1 -V "work.$stage" -o "$out/$stage.spv"
    spirv-val --target-env vulkan1.1 "$out/$stage.spv"
done
cc -Wall -Wextra -Werror -O2 queues.c -lvulkan -o "$out/pair"
VK_DRIVER_FILES=/path/to/lvp_icd.json \
VK_INSTANCE_LAYERS=VK_LAYER_KHRONOS_validation \
VK_LAYER_ENABLES=VK_VALIDATION_FEATURE_ENABLE_SYNCHRONIZATION_VALIDATION_EXT \
    "$out/pair" "$out" software serial both > "$out/check.txt"
python3 -B timings.py --software "$out/check.txt"
```

Software mode runs three pairs to check correctness. Device mode requires
dynamic rendering, a graphics and compute family, host-coherent mapped buffers
and a renderable RGBA32_UINT image. It runs 191 pairs and discards the first 31
for timing. Unsupported configurations fail instead of substituting another
queue arrangement. For example, after selecting the target ICD in a clean
process environment, use the following command pair.

```sh
"$out/pair" "$out" device serial host > "$out/serial.txt"
python3 -B timings.py "$out/serial.txt"
```

| Mode | Queue for the second job |
| --- | --- |
| serial | Same queue, with an execution barrier between the jobs |
| free | Same queue, without an additional dependency between the jobs |
| peer | Second queue of the same graphics family |
| dedicated | A compute family without graphics |

Always submit the drawing job first. Each job has its own command pool, command
buffer and fence. The CPU waits for both fences before starting the next pair.
The host mode omits all GPU timestamp queries. The both mode also records
timestamps within each individual queue. Read results from the JSON printed
by timings.py, which accepts raw stdout or DroidDeck's native JSON envelope.

## Interpretation

Compare wallMs across modes on the same device and driver at matched clocks.
This measures the entire interval from the first submit until both jobs finish,
including host submission and wait overhead. Check firstSubmitMs for stalls.
Use graphicsMs and computeMs to diagnose slowdowns within each queue. A
timestamp interval may include stalls or scheduling delays. Clocks from two
different queues are never subtracted from one another.

Run both orders of the configurations, with and without timestamps. Record
frequency coverage and thermal state separately. If the pair completes sooner
with independent queues, a game could benefit only for work that has no
conflicting accesses or synchronization dependencies. Keep game rendering and
presentation measurements separate from this throughput test.

## Isolated Turnip control

The optional kgsl-peer.patch is for a disposable DD-Turnip 1.5.0 Linux lab
build on A8xx with KGSL. Apply with git apply from Mesa after the Linux patches.
It keeps the normal count unless DD_LAB_KGSL_PEER=1 is set for the probe and
the graphics family is a single real queue without a driver emulation override.
Set this only for the pair executable. The new queue follows the existing
kernel context creation path. Check the same binary in serial and peer modes.
This workload uses no shared writable data across the two queues. It provides
no assurance about multi-context resource synchronization in games.

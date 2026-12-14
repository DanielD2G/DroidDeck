# Adreno 840 data dependency tests

Measure correctness, not speed. This diagnostic uses three small compute shaders
and the IR3 assembly override of the DD-Turnip 1.5.0 laboratory build with strided
and compute hoist. The code in this directory is independent of any game.
Each invocation writes a single word back to its own input location. Only the
arithmetic data path changes. Register allocation, index calculation, bounds,
memory operations and their synchronization flags remain fixed.

Do not set an override globally or use test variants in games. Some intentionally
produce wrong values. The generator requires the known binary hash and the full
instruction text of each original. It stops when the compiler output changes.

## Build and validate on Linux ARM64

Use a Vulkan loader and headers, glslangValidator 15.1.0 and SPIRV-Tools.
The optional software run requires a CPU Vulkan device selected by its ICD.

```sh
cc -O2 -Wall -Wextra -Werror check.c -lvulkan -o check
for name in raw fp reciprocal; do
    glslangValidator -V "$name.comp" -o "$name.spv"
    spirv-val "$name.spv"
    VK_DRIVER_FILES="$LAVAPIPE_ICD" ./check "$name.spv" software "$name"
done
```

Run on the intended tablet with an exclusive test window. Put the executable,
the three SPIR-V files and a private manifest for the reference library in a
temporary rootfs directory. Use DroidDeck's native command without starting a
game. The directory must already exist and be executable by the app. Capture
the complete JSON returned by each invocation.

```bash
capture_delay_probe() {
    local name=$1 mode=$2 action=$3
    local -a opts=()
    if [[ "$mode" != original ]]; then
        opts+=(--env "IR3_SHADER_OVERRIDE_PATH=$guest/$mode")
    fi
    local result="$captures/$name-$mode-$action.json"
    test ! -e "$result" || return 1
    tools/droiddeckctl --serial "$serial" native --timeout 12 \
        --env "VK_DRIVER_FILES=$guest/icd.json" --env "VK_ICD_FILENAMES=$guest/icd.json" \
        --env "XDG_RUNTIME_DIR=$guest" --env MESA_SHADER_CACHE_DISABLE=true \
        --env IR3_SHADER_DEBUG=cs --env TU_DEBUG=sysmem "${opts[@]}" \
        -- "$guest/check" "$guest/$name.spv" "$action" "$name" > "$result"
}
for name in raw fp reciprocal; do capture_delay_probe "$name" original compile; done
python3 -B "$lab/delays.py" "$captures" --prepare "$staging"
```

Here `lab` is this directory, `guest` the private absolute path, `captures` an
empty local directory, `serial` the tablet and `staging` a fresh local path.
Copy the generated mode directories into the private guest directory. Compare
the disassembled instructions to the generated file before running each
variant. Verify both the original and the unchanged reassembly first. The
unchanged runs must complete with zero errors.

```bash
for name in raw fp reciprocal; do
    capture_delay_probe "$name" original verify
    modes=(control alu store wait4 wait3 wait2 wait1 wait0)
    if [[ "$name" == reciprocal ]]; then modes=(control gap5 gap4 gap3 gap2); fi
    for mode in "${modes[@]}"; do
        capture_delay_probe "$name" "$mode" compile || break
        python3 -B "$lab/delays.py" "$captures" --check "$name" "$mode" || break
        capture_delay_probe "$name" "$mode" verify || break
        python3 -B "$lab/delays.py" "$captures" --check "$name" "$mode" || break
    done
done
python3 -B "$lab/delays.py" "$captures"
```

Remove only the staged files after checking their hashes. The final report
requires 48 captures from one device. The runner returns 1 for arithmetic
mismatches. The report validates this status, all group counts, the exact
instruction sequence and the control results. Counts include unexpected
writes outside the active range. A passing case only describes its exact
instruction sequence and the conditions tested.

| Mode | Change |
|---|---|
| original, control | Compiled normally, then reassembled unchanged |
| alu | Two delay slots between dependent arithmetic operations instead of three |
| store | Five slots before the scalar STIB data read instead of six |
| wait4 to wait0 | Four through zero slots before that same data read |
| gap5 to gap2 | Five through two slots between exponent construction and RCP |

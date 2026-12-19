#!/usr/bin/env bash
set -euo pipefail
out=${1:?expected path to private build directory}
src=$(cd "$(dirname "$0")" && pwd)
flags=(-std=c11 -O2 -Wall -Wextra -Werror -Wno-missing-field-initializers -fPIC -fvisibility=hidden)
if [[ -n ${SYSROOT:-} ]]; then
    cc=("${LLVM:?}/clang" --target=aarch64-linux-gnu -fuse-ld=lld --sysroot="$SYSROOT" -nostdlib
        -isystem "$SYSROOT/usr/include/aarch64-linux-gnu" -I"${VULKAN_HEADERS:?}")
    libs=("$SYSROOT/usr/lib/aarch64-linux-gnu/libc.so.6")
else
    [[ $(uname -sm) == "Linux aarch64" ]]
    cc=(cc)
    libs=(-pthread)
fi
"${cc[@]}" "${flags[@]}" -shared -Wl,-z,defs,-Bsymbolic "$src/probe.c" "${libs[@]}" -o "$out/probe.so"
cp "$src/VkLayer_dd_calibration.json" "$out/"
cp "$src/smoke.py" "$out/"

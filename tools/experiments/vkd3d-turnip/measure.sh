#!/bin/bash
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
build=$(realpath "$1")
results=$(realpath "$2")
shaders=$(realpath "$3")
runtime=$(mktemp -d)
trap 'rm -rf "$runtime"' EXIT
mkdir "$runtime/probes"
cp "$shaders"/*.comp "$here/scatter.comp" "$here/grid.comp" "$runtime/probes/"
cp "$here/grid.comp" "$runtime/probes/read.comp"
for file in "$runtime"/probes/*.comp; do
    flags=()
    if [[ "$file" == */read.comp ]]; then flags=(-DREAD_GRID); fi
    glslangValidator --target-env vulkan1.2 -V "${flags[@]}" "$file" -o "$file.spv" >/dev/null
    spirv-val --target-env vulkan1.2 "$file.spv"
done
python3 "$here/build_probe.py" "$build"
XDG_RUNTIME_DIR="$runtime" MESA_SHADER_CACHE_DISABLE=true TU_DEBUG=sysmem FD_CHIP_ID=0xffff44050A31 \
    LD_PRELOAD="$build/src/freedreno/drm-shim/libfreedreno_noop_drm_shim.so" \
    python3 "$here/measure.py" "$build" "$results" "$runtime/probes"

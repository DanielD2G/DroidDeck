#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
driver=$(realpath "${1:?ICD shared object}")
shim=$(realpath "${2:?DRM shim shared object}")
out=$(mktemp -d)
trap 'rm -r "$out"' EXIT
gcc -Wall -Wextra -Werror rate.c -lvulkan -o "$out/depth"
glslangValidator -V -o "$out/vert.spv" triangle.vert
glslangValidator -V -o "$out/frag.spv" color.frag
cd "$out"
printf '{"file_format_version":"1.0.0","ICD":{"library_path":"%s","api_version":"1.4.0"}}' "$driver" >icd.json
export XDG_RUNTIME_DIR="$out" MESA_SHADER_CACHE_DISABLE=true TU_DEBUG=sysmem MESA_LOG_LEVEL=info FD_CHIP_ID=0xffff44050A31 VK_DRIVER_FILES="$out/icd.json"
unset WATCH BLEND NODEPTH RATE TU_DEBUG_FILE MESA_LOG_FILE
: >rate
LD_PRELOAD="$shim" ./depth >default.log 2>&1
TU_DEBUG_FILE="$out/rate" WATCH=1 LD_PRELOAD="$shim" ./depth >watch.log 2>&1
export TU_DEBUG=sysmem,coarse_depth
LD_PRELOAD="$shim" ./depth >on.log 2>&1
BLEND=1 LD_PRELOAD="$shim" ./depth >blend.log 2>&1
NODEPTH=1 LD_PRELOAD="$shim" ./depth >nodepth.log 2>&1
RATE=1 LD_PRELOAD="$shim" ./depth >rate.log 2>&1
cat watch.log
grep -q "coarse_depth applied" on.log
test ! -s rate
awk '/^pass / {p=$2} /coarse_depth enabled/ {a=(p==0)}
     /coarse_depth applied/ {n++; b=(p==1 && a)}
     /coarse_depth disabled/ {c=(p==1 && b)}
     END {exit !(p==2 && n==1 && c)}' watch.log
if grep 'coarse_depth applied' default.log blend.log nodepth.log rate.log; then exit 1; fi

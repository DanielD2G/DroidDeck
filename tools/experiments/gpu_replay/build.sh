#!/usr/bin/env bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out=${1:?expected absolute output directory containing vs.spv and draws.bin}
[[ "$out" == /* && -s "$out/draws.bin" && $(uname -sm) == "Linux aarch64" ]]
cd "$out"
echo 'e86acc02d532d5b2f4325b8ce3fc18fde0d0ae0beb1d554b49a797e4883d9569  vs.spv' | sha256sum -c -
spirv-val --scalar-block-layout --target-env vulkan1.3 vs.spv
spirv-opt --scalar-block-layout --target-env=vulkan1.3 --eliminate-dead-code-aggressive \
    --simplify-instructions --redundancy-elimination --eliminate-dead-code-aggressive \
    --compact-ids vs.spv -o opt.spv
spirv-val --scalar-block-layout --target-env vulkan1.3 opt.spv
glslangValidator -V "$OLDPWD/verify.frag" -o verify.spv
spirv-val --target-env vulkan1.3 verify.spv
glslangValidator -V -DMRT "$OLDPWD/verify.frag" -o mrt.spv
spirv-val --target-env vulkan1.3 mrt.spv
g++ -std=c++17 -Wall -Wextra -Werror -Wno-missing-field-initializers -O2 -fPIC -shared \
    -static-libstdc++ "$OLDPWD/player.cpp" -lvulkan -ldl -o player.so

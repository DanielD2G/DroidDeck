#!/usr/bin/env bash
set -euo pipefail
stage=${1:?scratch directory}
p=${2:?DroidDeck-Proton checkout}
components=${3:?DroidDeck-Components checkout}
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
rev=8d41b19f6c16bd2737722db1fc3230b1c2cc902f
ddp=948c77b35e365edb7bc2b54bef8b9fb923137ff3
sdk=registry.gitlab.steamos.cloud/proton/steamrt4/sdk/arm64-llvm:4.0.20260714.251823-0
fixup="$components/tools/linux-nightly/fex-patches.patch"
test "$(shasum -a 256 "$fixup" | cut -d' ' -f1)" = 4c2d280d8e53f660e342bea517258049cbd91f1debaf9fd0f41483bdb1506539
mkdir "$stage"
stage=$(cd "$stage" && pwd)
mkdir "$stage/source"
git -C "$p/FEX" archive "$rev" | tar -xf - -C "$stage/source"
for mod in External/{fmt,range-v3,rpmalloc,unordered_dense,vixl,xxhash,zydis,Catch2} Source/Common/cpp-optparse; do
    obj=$(git -C "$p/FEX" rev-parse "$rev:$mod")
    git -C "$p/FEX/$mod" archive "$obj" | tar -xf - -C "$stage/source/$mod"
done
zydis=$(git -C "$p/FEX" rev-parse "$rev:External/zydis")
zycore=$(git -C "$p/FEX/External/zydis" rev-parse "$zydis:dependencies/zycore")
git -C "$p/FEX/External/zydis/dependencies/zycore" archive "$zycore" | tar -xf - -C "$stage/source/External/zydis/dependencies/zycore"
git -C "$p" archive "$ddp" patches/fex | tar -xf - -C "$stage"
cp "$fixup" "$stage/series.patch"
cp "$here/merge-first.patch" "$here/scalar.c" "$stage"
docker run --rm -i -v "$stage:/w" -w /w "$sdk" bash -es <<'BUILD'
set -euo pipefail
patch -Np1 < series.patch
for f in patches/fex/*.patch; do patch -d source -Np1 < "$f"; done
cmake -S source -B build -G Ninja -Wno-dev \
    -DCMAKE_BUILD_TYPE=Release -DTUNE_CPU=none -DRANGES_NATIVE=OFF \
    -DOVERRIDE_VERSION=FEX-2612-49-g8d41b19 -DOVERRIDE_HASH=8d41b19f6c16bd2737722db1fc3230b1c2cc902f \
    -DCMAKE_TOOLCHAIN_FILE=/w/source/Data/CMake/toolchain_mingw.cmake \
    -DMINGW_TRIPLE=arm64ec-w64-mingw32 -DCMAKE_INSTALL_PREFIX=/usr \
    -DCMAKE_INSTALL_LIBDIR=/usr/lib/wine/aarch64-windows \
    -DENABLE_JEMALLOC_GLIBC_ALLOC=False -DENABLE_LTO=False -DENABLE_ASSERTIONS=False -DBUILD_TESTING=False
for variant in base afp;do
    if [[ $variant == afp ]];then patch -d source -Np1 < merge-first.patch;fi
    ninja -C build -j9 arm64ecfex
    cp build/Bin/libarm64ecfex.dll "$variant.dll"
    arm64ec-w64-mingw32-strip --strip-all "$variant.dll"
    llvm-readobj --coff-load-config "$variant.dll" > "$variant.config"
    grep -q CHPEMetadata "$variant.config"
    grep -aq compilefault "$variant.dll"
done
x86_64-w64-mingw32-clang -O2 -Wall -Werror -mavx -s scalar.c -o scalar.exe
sha256sum base.dll afp.dll scalar.exe
BUILD

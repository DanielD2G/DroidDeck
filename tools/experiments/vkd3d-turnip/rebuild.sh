#!/usr/bin/env bash
set -euo pipefail

build_vkd3d() {
    export PATH=/opt/llvm-mingw/bin:$PATH
    mkdir /vkd3d
    cd /vkd3d
    tar -C /src --exclude=.git -cf - . | tar xf -
    for patch in /series/*.patch; do git apply "$patch"; done
    sed -i 's/@VCS_TAG@/cae8353ed7959c40/g' vkd3d_build.h.in
    local suffix=ddgfx
    if [[ $1 == interleave || $1 == ubwc || $1 == scoped ]]; then suffix=overlap; fi
    sed -i "s/@VCS_TAG@/cae8353-$suffix/g" vkd3d_version.h.in
    meson setup /vkbuild . --cross-file build-arm64x.txt --buildtype release \
        -Db_ndebug=true -Denable_extended_emulation=true
    if [[ $1 == ubwc || $1 == scoped ]]; then git apply /interleave.patch; fi
    for mode in control candidate; do
        if [[ $mode == candidate ]]; then
            if [[ $1 == interleave ]]; then
                git apply /interleave.patch
            elif [[ $1 == ubwc ]]; then
                git apply /exp/turnip-private-images.patch
            elif [[ $1 == scoped ]]; then
                git apply /exp/turnip-resource-barrier.patch
            else
                git apply /exp/observed.patch /exp/roots.patch
            fi
        fi
        ninja -C /vkbuild -j6
        for name in d3d12 d3d12core; do
            target="/out/$mode/$name.dll"
            arm64ec-w64-mingw32-strip -o "$target" "/vkbuild/libs/$name/$name.dll"
            llvm-readobj --file-headers --coff-exports --coff-load-config "$target" > "$target.txt"
            grep -q 'Machine: IMAGE_FILE_MACHINE_ARM64X' "$target.txt"
            grep -q 'CHPEMetadataPointer: 0x18' "$target.txt"
            grep '  Name: ' "$target.txt" > "$target.exports"
        done
    done
    for name in d3d12 d3d12core; do
        cmp "/out/control/$name.dll.exports" "/out/candidate/$name.dll.exports"
    done
}

build_turnip() {
    export DEBIAN_FRONTEND=noninteractive
    apt-get update
    apt-get install -y --no-install-recommends bison build-essential ca-certificates flex git glslang-tools \
        libdrm-dev libelf-dev libexpat1-dev libgmock-dev libgtest-dev libudev-dev libunwind-dev \
        libvulkan-dev libwayland-dev libx11-xcb-dev libxcb-dri3-dev libxcb-keysyms1-dev \
        libxcb-present-dev libxcb-randr0-dev libxcb-shm0-dev libxcb-sync-dev libxcb-xfixes0-dev \
        libxrandr-dev libxshmfence-dev libzstd-dev ninja-build pkg-config python3-mako python3-packaging \
        python3-pip python3-ply python3-setuptools python3-yaml spirv-tools wayland-protocols zlib1g-dev
    python3 -m pip install --break-system-packages meson==1.10.0
    cp -a /src/mesa /mesa
    cd /mesa
    python3 /src/drivers/scripts/apply_patches.py linux /mesa
    meson setup /build . --buildtype release -Dvulkan-drivers=freedreno -Dfreedreno-kmds=msm,kgsl \
        -Dgallium-drivers= -Dplatforms=wayland,x11 -Dopengl=false -Dgbm=disabled -Dglx=disabled \
        -Degl=disabled -Dllvm=disabled -Dvulkan-layers= -Dtools=drm-shim -Dvideo-codecs= \
        -Dxmlconfig=disabled -Dbuild-tests=true -Dlibunwind=disabled
    local variants=(control candidate compact)
    if [[ $1 == strided ]]; then variants=(control strided); fi
    if [[ $1 == select || $1 == tile || $1 == paired || $1 == hoist ]]; then variants=(strided "$1"); fi
    if [[ $1 == fragment || $1 == coarse || $1 == subgroup || $1 == record || $1 == lanes || $1 == wave-div || $1 == shared3 || $1 == wave-shared || $1 == draws || $1 == occupancy ]]; then variants=(hoist "$1"); git apply /exp/ir3-strided.patch; fi
    if [[ $1 == invocations || $1 == texture ]]; then variants=(params "$1"); git apply /exp/ir3-strided.patch /exp/ir3-hoist.patch; fi
    if [[ $1 == instance ]]; then variants=(hoist params instance reuse); git apply /exp/ir3-strided.patch; fi
    if [[ $1 == square ]]; then variants=(hoist inline square); git apply /exp/ir3-strided.patch; fi
    if [[ $1 == branches || $1 == rows || $1 == vertex ]]; then
        variants=(square-params common loop-schedule)
        if [[ $1 != branches ]]; then variants=(square-params "$1"); fi
        git apply /exp/ir3-strided.patch /exp/ir3-hoist.patch /exp/turnip-linux.patch /exp/ir3-square.patch
    fi
    if [[ $1 == square-params ]]; then
        variants=(square square-params)
        git apply /exp/ir3-strided.patch /exp/ir3-hoist.patch /exp/turnip-linux.patch
    fi
    for mode in "${variants[@]}"; do
        case "$mode" in
            candidate|inline) git apply /exp/turnip-linux.patch ;;
            square) git apply /exp/ir3-square.patch ;;
            wave-shared) git apply /exp/ir3-shared3.patch; git apply /exp/ir3-wave-div.patch ;;
            occupancy) git apply /exp/barriers/cche.patch /exp/ir3-occupancy.patch ;;
            compact) git apply /exp/ir3-compact.patch ;;
            strided) git apply /exp/ir3-strided.patch ;;
            select|hoist|fragment|subgroup|record|lanes|wave-div|shared3) git apply "/exp/ir3-$mode.patch" ;;
            params|square-params) git apply /exp/turnip-indirect-params.patch ;;
            texture|common|rows|vertex) git apply "/exp/ir3-$mode.patch" ;;
            loop-schedule)
                git apply -R /exp/ir3-common.patch
                git apply /exp/ir3-loop-schedule.patch
                ;;
            invocations) git apply /exp/turnip-draws.patch; git apply /exp/turnip-invocations.patch ;;
            instance|reuse) git apply "/exp/turnip-$mode.patch" ;;
            tile|paired|coarse|draws) git apply "/exp/turnip-$mode.patch" ;;
        esac
        ninja -C /build -j8 src/freedreno/vulkan/libvulkan_freedreno.so \
            src/freedreno/drm-shim/libfreedreno_noop_drm_shim.so src/freedreno/ir3/ir3_delay_test \
            src/freedreno/ir3/ir3_disasm
        for test in ir3_delay_test ir3_disasm; do
            "/build/src/freedreno/ir3/$test" > "/out/$mode/$test.log" 2>&1
        done
        case "$mode" in
            subgroup|record|lanes|wave-div|shared3) tests=("$mode") ;;
            square|square-params|loop-schedule|vertex) tests=(square) ;;
            common|rows) tests=(square "$mode") ;;
            wave-shared) tests=(shared3 wave-div) ;;
            *) tests=() ;;
        esac
        for test in "${tests[@]}"; do
            python3 /exp/check_subgroup.py /build "$test" >"/out/$mode/$test.log" 2>&1 || {
                cat "/out/$mode/$test.log" >&2
                return 1
            }
        done
        strip -o "/out/$mode/libvulkan_freedreno.so" /build/src/freedreno/vulkan/libvulkan_freedreno.so
        if [[ $1 == turnip && $mode != control ]]; then
            DD_VARIANT="$mode" bash /exp/measure.sh /build /out /shaders
        fi
    done
    if [[ $1 == turnip ]]; then
        python3 /exp/package.py /src /vk /out /out/dist
    else
        python3 /exp/package.py /src "--$1" /out /out/dist
    fi
}

if [[ $0 == /exp/rebuild.sh && -f /.dockerenv ]]; then
    case "$1" in
        vkd3d|interleave|ubwc|scoped) build_vkd3d "$1" ;;
        turnip|strided|select|tile|paired|hoist|fragment|coarse|subgroup|record|lanes|wave-div|shared3|wave-shared|draws|occupancy|square|square-params|instance|invocations|texture|branches|rows|vertex) build_turnip "$1" ;;
        *) exit 2 ;;
    esac
    exit
fi

here=$(cd "$(dirname "$0")" && pwd)
if [[ $# == 3 && ( $1 == --strided || $1 == --select || $1 == --tile || $1 == --paired || $1 == --hoist || $1 == --fragment || $1 == --coarse || $1 == --subgroup || $1 == --record || $1 == --lanes || $1 == --wave-div || $1 == --shared3 || $1 == --wave-shared || $1 == --draws || $1 == --occupancy || $1 == --square || $1 == --square-params || $1 == --instance || $1 == --invocations || $1 == --texture || $1 == --branches || $1 == --rows || $1 == --vertex ) ]]; then
    turnip=$(cd "$2" && pwd)
    grep -q 34f66dd5a0da928427228f93a0c83e8d87718b98 "$turnip/NOTICE"
    mkdir "$3"
    out=$(cd "$3" && pwd)
    if [[ $1 == --strided ]]; then
        mkdir "$out"/{control,strided}
    elif [[ $1 == --invocations || $1 == --texture ]]; then
        mkdir "$out/params" "$out/${1#--}"
    elif [[ $1 == --instance ]]; then
        mkdir "$out"/{hoist,params,instance,reuse}
    elif [[ $1 == --rows || $1 == --vertex ]]; then
        mkdir "$out/square-params" "$out/${1#--}"
    elif [[ $1 == --branches ]]; then
        mkdir "$out"/{square-params,common,loop-schedule}
    elif [[ $1 == --square-params ]]; then
        mkdir "$out"/{square,square-params}
    elif [[ $1 == --square ]]; then
        mkdir "$out"/{hoist,inline,square}
    elif [[ $1 == --fragment || $1 == --coarse || $1 == --subgroup || $1 == --record || $1 == --lanes || $1 == --wave-div || $1 == --shared3 || $1 == --wave-shared || $1 == --draws || $1 == --occupancy ]]; then
        mkdir "$out/hoist" "$out/${1#--}"
    else
        mkdir "$out/strided" "$out/${1#--}"
    fi
    docker run --rm --platform linux/arm64 -v "$here:/exp:ro" -v "$out:/out" \
        -v "$turnip:/src:ro" ubuntu:24.04 bash /exp/rebuild.sh "${1#--}"
    exit
fi
if [[ $# != 5 ]]; then
    echo "usage: $0 DD-Turnip-v1.4.2-source|--interleave|--ubwc|--scoped vkd3d-proton DroidDeck-Proton new-output-dir i386-windows" >&2
    echo "       $0 --strided|--select|--tile|--paired|--hoist|--fragment|--coarse|--subgroup|--record|--lanes|--wave-div|--shared3|--wave-shared|--draws|--occupancy|--square|--square-params|--instance|--invocations|--texture|--branches|--rows|--vertex DD-Turnip-v1.5.0-source new-output-dir" >&2
    exit 2
fi
mode=vkd3d
vkd3d=$(cd "$2" && pwd)
proton=$(cd "$3" && pwd)
if [[ $1 == --interleave || $1 == --ubwc || $1 == --scoped ]]; then
    mode=${1#--}
    batch=$proton/patches/vkd3d-proton/0005-vkd3d-interleave-whole-direct-batches.patch
    test -s "$batch"
else
    turnip=$(cd "$1" && pwd)
    grep -q 65315b54f0d58875e756846ba6a3fca8816b77b0 "$turnip/NOTICE"
fi
test "$(git -C "$vkd3d" rev-parse HEAD)" = cae8353ed7959c448ac976342052de1ec2b81715
test -z "$(git -C "$vkd3d" status --porcelain)"
git -C "$vkd3d" submodule status --recursive | awk '/^[+U-]/ {exit 1}'
if [[ $mode == vkd3d ]]; then
    python3 "$here/check.py" "$vkd3d"
    python3 "$here/check_roots.py" "$vkd3d"
else
    python3 "$here/check_interleave.py" "$vkd3d" "$batch"
fi
test -s "$5/d3d12.dll" && test -s "$5/d3d12core.dll" || exit 2
mkdir "$4"
out=$(cd "$4" && pwd)
mkdir "$out"/{control,candidate,compact}
git -C "$proton" archive eeeb222d4c232e2a1f32b4f638c74d0a60754423 patches/vkd3d-proton | tar -xf - -C "$out"
common=(--rm --platform linux/arm64 -v "$here:/exp:ro" -v "$out:/out")
if [[ $mode == interleave || $mode == ubwc || $mode == scoped ]]; then
    common+=(-v "$batch:/interleave.patch:ro")
fi
docker run "${common[@]}" -v "$vkd3d:/src:ro" -v "$out/patches/vkd3d-proton:/series:ro" \
    --entrypoint /bin/bash registry.gitlab.steamos.cloud/proton/steamrt4/sdk/arm64-llvm:4.0.20260714.251823-0 \
    /exp/rebuild.sh "$mode"
if [[ $mode == interleave || $mode == ubwc || $mode == scoped ]]; then
    python3 "$here/interleave.py" "$out" "$vkd3d" "$5" "$mode"
    exit
fi
docker run "${common[@]}" -v "$turnip:/src:ro" -v "$vkd3d:/vk:ro" \
    -v "$here/../../upscale/layer/shaders:/shaders:ro" ubuntu:24.04 bash /exp/rebuild.sh turnip
python3 "$here/wcp.py" "$out/dist" "$5"

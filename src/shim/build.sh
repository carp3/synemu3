#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the guest libraries (ARMv7, QNX 6.5 ABI, freestanding) with clang and an LLVM linker (ld.lld).
# Usage: build.sh <firmware libc.so.3> <eMMC raw image>      Output: out/*.so*
# Called by prepare.py. The libraries link against the firmware's own libc, which is not part of this repo.
set -euo pipefail
LIBC=${1:?usage: build.sh <libc.so.3> <ford-emmc.raw>}
RAW=${2:?usage: build.sh <libc.so.3> <ford-emmc.raw>}
LIBC=$(cd "$(dirname "$LIBC")" && pwd)/$(basename "$LIBC")
RAW=$(cd "$(dirname "$RAW")" && pwd)/$(basename "$RAW")
cd "$(dirname "$0")"
find_lld() {
  [[ -n ${LLD:-} ]] && { echo "$LLD"; return; }
  command -v ld.lld && return
  if command -v brew >/dev/null && [[ -x $(brew --prefix lld 2>/dev/null)/bin/ld.lld ]]; then echo "$(brew --prefix lld)/bin/ld.lld"; return; fi
  ls ~/.rustup/toolchains/*/lib/rustlib/*/bin/rust-lld 2>/dev/null | head -1
}
LLD=$(find_lld || true)
[[ -n $LLD && -x $LLD ]] || { echo "need ld.lld (brew install lld)" >&2; exit 1; }
FLAVOR=(); [[ $(basename "$LLD") == rust-lld ]] && FLAVOR=(-flavor gnu)
mkdir -p lib out
[[ $LIBC == $PWD/lib/libc.so.3 ]] || cp "$LIBC" lib/libc.so.3
CF=(-target armv7-none-eabi -march=armv7-a -mfloat-abi=soft -ffreestanding -fPIC -Os -mno-unaligned-access
    -Wno-incompatible-library-redeclaration -Wno-builtin-requires-header -Wno-int-conversion -Wno-pointer-sign -Wno-deprecated-non-prototype)
LD=("$LLD" ${FLAVOR[@]+"${FLAVOR[@]}"} -shared -z max-page-size=4096 -z common-page-size=4096 -z norelro -z noseparate-code
    --no-rosegment --hash-style=sysv --no-eh-frame-hdr -z nognustack)
cc() { clang "${CF[@]}" -c "$1.c" -o "out/$1.o"; }
for f in gb gl egl screen aeabi dce memmgr agnss tracelog; do cc $f; done
# Screen, EGL and GLES all live in libscreen.so.1; libEGL.so.1 and libGLESv2.so.1 are empty libraries that depend
# on it, so every process gets one implementation (one bridge queue, one lock) whichever library it loads.
"${LD[@]}" -soname libscreen.so.1 -o out/libscreen.so.1 out/gb.o out/gl.o out/egl.o out/screen.o out/aeabi.o -Llib -l:libc.so.3
echo 'int synemu3_marker;' > out/empty.c
clang "${CF[@]}" -c out/empty.c -o out/empty.o
"${LD[@]}" -soname libEGL.so.1 -o out/libEGL.so.1 out/empty.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
"${LD[@]}" -soname libGLESv2.so.1 -o out/libGLESv2.so.1 out/empty.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
# Video decode (libdce, IVA-HD) -> host decoder over the bridge; TILER memory manager -> plain memory
"${LD[@]}" -soname libdce.so.1 -o out/libdce.so.1 out/dce.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
"${LD[@]}" -soname libmemmgr.so.1 -o out/libmemmgr.so.1 out/memmgr.o -Llib -l:libc.so.3
# GNSS: libagnss.so.1 stand-in for NAV_Manager (position from the web UI); the original is kept as libagnsT.so.1
python3 agnss_orig.py "$RAW" out/libagnsT.so.1
"${LD[@]}" -soname libagnss.so.1 -o out/libagnss.so.1 out/agnss.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1 -l:libagnsT.so.1
# Debug helper: LD_PRELOAD=/proc/boot/libtracelog.so prints trace_logf() output to stderr
"${LD[@]}" -soname libtracelog.so -o out/libtracelog.so out/tracelog.o -Llib -l:libc.so.3
ls -l out/*.so*

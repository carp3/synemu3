#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Build the guest libraries (ARMv7, QNX 6.5 ABI, freestanding) with clang and an LLVM linker (ld.lld).
# Usage: build.sh [<eMMC raw image>]      Output: out/*.so*
# The libraries need libc.so.3 and libagnsT.so.1 only by name (undefined symbols stay unresolved in a shared
# object), so they link against empty stand-ins with those sonames: the output is byte-identical to linking against
# the firmware's own libc, needs no firmware and can be prebuilt (Windows package: prebuilt/).
# With the raw image, the firmware's original GNSS library is also copied out (out/libagnsT.so.1, agnss_orig.py);
# prepare.py does that step itself when it uses prebuilt libraries.
set -euo pipefail
RAW=${1:-}
[[ -z $RAW ]] || RAW=$(cd "$(dirname "$RAW")" && pwd)/$(basename "$RAW")
cd "$(dirname "$0")"
find_lld() {
  [[ -n ${LLD:-} ]] && { echo "$LLD"; return; }
  command -v ld.lld && return
  if command -v brew >/dev/null && [[ -x $(brew --prefix lld 2>/dev/null)/bin/ld.lld ]]; then echo "$(brew --prefix lld)/bin/ld.lld"; return; fi
  ls ~/.rustup/toolchains/*/lib/rustlib/*/bin/rust-lld 2>/dev/null | head -1
}
LLD=$(find_lld || true)
[[ -n $LLD && -x $LLD ]] || { echo "need ld.lld (macOS: brew install lld; Debian/Ubuntu: apt install lld)" >&2; exit 1; }
FLAVOR=(-flavor gnu -m armelf_linux_eabi)   # explicit: MSYS2's lld picks its MinGW (PE) driver when no ELF emulation is given
mkdir -p lib out
CF=(-target armv7-none-eabi -march=armv7-a -mfloat-abi=soft -ffreestanding -fPIC -Os -mno-unaligned-access
    -Wno-incompatible-library-redeclaration -Wno-builtin-requires-header -Wno-int-conversion -Wno-pointer-sign -Wno-deprecated-non-prototype
    -Wno-unknown-warning-option)   # older clang (e.g. 14 on Ubuntu 22.04) lacks the last one
LD=("$LLD" ${FLAVOR[@]+"${FLAVOR[@]}"} -shared -z max-page-size=4096 -z common-page-size=4096 -z norelro -z noseparate-code
    --no-rosegment --hash-style=sysv --no-eh-frame-hdr -z nognustack)
cc() { clang "${CF[@]}" -c "$1.c" -o "out/$1.o"; }
for f in gb gl egl screen aeabi dce memmgr agnss tracelog; do cc $f; done
echo 'int synemu3_marker;' > out/empty.c
clang "${CF[@]}" -c out/empty.c -o out/empty.o
"${LD[@]}" -soname libc.so.3 -o lib/libc.so.3 out/empty.o          # stand-ins (see above)
# the firmware's libagnsT exports _end, _edata and __bss_start, which makes the linker export them from libagnss too
echo 'char __bss_start, _end, _edata;' > out/agnsT.c
clang "${CF[@]}" -c out/agnsT.c -o out/agnsT.o
"${LD[@]}" -soname libagnsT.so.1 -o lib/libagnsT.so.1 out/agnsT.o
# Screen, EGL and GLES all live in libscreen.so.1; libEGL.so.1 and libGLESv2.so.1 are empty libraries that depend
# on it, so every process gets one implementation (one bridge queue, one lock) whichever library it loads.
"${LD[@]}" -soname libscreen.so.1 -o out/libscreen.so.1 out/gb.o out/gl.o out/egl.o out/screen.o out/aeabi.o -Llib -l:libc.so.3
"${LD[@]}" -soname libEGL.so.1 -o out/libEGL.so.1 out/empty.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
"${LD[@]}" -soname libGLESv2.so.1 -o out/libGLESv2.so.1 out/empty.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
# Video decode (libdce, IVA-HD) -> host decoder over the bridge; TILER memory manager -> plain memory
"${LD[@]}" -soname libdce.so.1 -o out/libdce.so.1 out/dce.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1
"${LD[@]}" -soname libmemmgr.so.1 -o out/libmemmgr.so.1 out/memmgr.o -Llib -l:libc.so.3
# GNSS: libagnss.so.1 stand-in for NAV_Manager (position from the web UI); the original is kept as libagnsT.so.1
[[ -z $RAW ]] || python3 agnss_orig.py "$RAW" out/libagnsT.so.1
"${LD[@]}" -soname libagnss.so.1 -o out/libagnss.so.1 out/agnss.o -Llib -l:libc.so.3 -Lout -l:libscreen.so.1 -l:libagnsT.so.1
# Debug helper: LD_PRELOAD=/proc/boot/libtracelog.so prints trace_logf() output to stderr
"${LD[@]}" -soname libtracelog.so -o out/libtracelog.so out/tracelog.o -Llib -l:libc.so.3
# File manager helper (/proc/boot/synemu-files): a plain executable. Its libc.so.3 stand-in names the functions it
# calls (an executable may not leave symbols unresolved); the loader takes them from the unit's real libc.
clang "${CF[@]}" -c files.c -o out/files.o
mkdir -p lib/exe
printf 'void %s(void){}\n' mmap_device_memory open close read write lseek64 lstat stat readlink opendir readdir closedir \
  mkdir unlink rmdir rename delay ClockTime ClockId spawn waitpid __get_errno_ptr memcpy memmove strlen _init_libc exit > out/libc_exe.c
clang "${CF[@]}" -fno-builtin -c out/libc_exe.c -o out/libc_exe.o
"${LD[@]}" -soname libc.so.3 -o lib/exe/libc.so.3 out/libc_exe.o
# MSYS2 (the Windows build) turns arguments that look like Unix paths into Windows ones for native programs: the
# loader path became D:/a/_temp/msys64/usr/lib/ldqnx.so.2 and QNX could not start the helper. Keep it, and check.
MSYS2_ARG_CONV_EXCL='--dynamic-linker=' \
"$LLD" ${FLAVOR[@]+"${FLAVOR[@]}"} -z max-page-size=4096 -z norelro -z noseparate-code --hash-style=sysv --no-eh-frame-hdr \
  -z nognustack --image-base=0x100000 --dynamic-linker=/usr/lib/ldqnx.so.2 -o out/synemu-files out/files.o \
  -Llib/exe -l:libc.so.3
interp=$(head -c 512 out/synemu-files | LC_ALL=C tr -c '[:print:]' '\n' | LC_ALL=C grep -m1 'ldqnx' || true)
[ "$interp" = /usr/lib/ldqnx.so.2 ] || { echo "synemu-files: wrong program loader '$interp'" >&2; exit 1; }
ls -l out/*.so* out/synemu-files

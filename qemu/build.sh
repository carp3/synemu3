#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Download QEMU 11.1.2, apply the synemu3 patch (OMAP5432 board, SD/eMMC fixes, host-sleep clock) and build
# qemu-system-arm, qemu-img and qemu-io into ../bin. Called by install.sh.
# QEMU's configure sets up a Python environment for its build and may fetch small packages it needs
# (setuptools, wheel) from PyPI.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(cd .. && pwd)
VER=11.1.2
TARBALL=qemu-$VER.tar.xz
SHA256=731b5681e4bb18be313231579b8efd0296c5b015fa36dc533874b639ba838016
URL=https://download.qemu.org/$TARBALL
WORK=$ROOT/build/qemu
mkdir -p "$WORK" "$ROOT/bin"

if [[ ! -f $WORK/$TARBALL ]]; then
  echo "Downloading $URL"
  curl -fL --retry 3 -o "$WORK/$TARBALL.part" "$URL"
  mv "$WORK/$TARBALL.part" "$WORK/$TARBALL"
fi
SHACHECK="shasum -a 256"; command -v shasum >/dev/null || SHACHECK=sha256sum
echo "$SHA256  $WORK/$TARBALL" | $SHACHECK -c - >/dev/null || { echo "QEMU tarball checksum mismatch: delete $WORK/$TARBALL and retry" >&2; exit 1; }

SRC=$WORK/qemu-$VER
# The stamp holds the patch's checksum (CI restores build/qemu from its cache, where file times mean nothing);
# an empty stamp (older checkouts) falls back to comparing times.
PSUM=$($SHACHECK "synemu3-qemu-$VER.patch" | cut -d' ' -f1)
stale() {
  [[ -f $SRC/.synemu3-patched ]] || return 0
  if [[ -s $SRC/.synemu3-patched ]]; then [[ $(cat "$SRC/.synemu3-patched") != "$PSUM" ]]
  else [[ synemu3-qemu-$VER.patch -nt $SRC/.synemu3-patched ]]; fi
}
if stale; then
  rm -rf "$SRC"
  echo "Unpacking QEMU $VER"
  # MSYS2 tar cannot create the symlinks in these (unused) firmware sources and test scripts
  SKIP=(); [[ $(uname -s) == MINGW* || $(uname -s) == MSYS* ]] && SKIP=(--exclude="qemu-$VER/roms/*" --exclude="qemu-$VER/tests/lcitool")
  tar -xf "$WORK/$TARBALL" -C "$WORK" ${SKIP[@]+"${SKIP[@]}"}
  patch -d "$SRC" -p1 --quiet < "synemu3-qemu-$VER.patch"
  echo "$PSUM" > "$SRC/.synemu3-patched"
  rm -rf "$WORK/build-$VER"
fi

EXTRA_CFLAGS=() EXTRA_LDFLAGS=()
if command -v brew >/dev/null; then
  DTC=$(brew --prefix dtc)
  EXTRA_CFLAGS=(--extra-cflags="-I$DTC/include")
  EXTRA_LDFLAGS=(--extra-ldflags="-L$DTC/lib")
fi
# Sound output: the host's own audio system (a system library, nothing to download)
EXE=
case "$(uname -s)" in
  Darwin) AUDIO=coreaudio ;;
  MINGW*|MSYS*|CYGWIN*) AUDIO=dsound; EXE=.exe ;;   # MSYS2 UCRT64 (see .github/workflows/windows.yml)
  *) AUDIO=pa ;;
esac
# Linux: -O3 and link-time optimisation, about 10% less time to the HMI (3 starts of each, in turns). Not on Windows:
# clang's LTO tears apart the __try1 block that closes sockets (util/oslib-win32.c), so QEMU crashes when a connection
# ends. Not tried on macOS.
OPT=(); [[ $(uname -s) == Linux ]] && OPT=(-Doptimization=3 --enable-lto --disable-qom-cast-debug)
# A phone on the host's USB (Android Auto) is passed to the unit with QEMU's usb-host, which needs libusb. Optional:
# without it everything else works.
USB=disabled; pkg-config --exists libusb-1.0 2>/dev/null && USB=enabled
B=$WORK/build-$VER
mkdir -p "$B"
if [[ ! -f $B/build.ninja ]]; then
  (cd "$B" && "$SRC/configure" --target-list=arm-softmmu --without-default-features --enable-tcg --enable-fdt --enable-slirp \
     --enable-$AUDIO --audio-drv-list=$AUDIO \
     -Dlibusb=$USB --enable-tools ${EXTRA_CFLAGS[@]+"${EXTRA_CFLAGS[@]}"} ${EXTRA_LDFLAGS[@]+"${EXTRA_LDFLAGS[@]}"} --disable-docs --disable-werror \
     --disable-guest-agent --disable-rust ${OPT[@]+"${OPT[@]}"})
else
  # meson writes '#define X' (no value); with the Windows Python of MSYS2 its lines end in CRLF
  conf() { tr -d '\r' < "$B/config-host.h" | grep -iE "^#define $1( 1)?\$" >/dev/null; }
  conf CONFIG_SLIRP || "$B/pyvenv/bin/meson" configure "$B" -Dslirp=enabled
  [[ $USB == disabled ]] || conf CONFIG_USB_LIBUSB || "$B/pyvenv/bin/meson" configure "$B" -Dlibusb=enabled
  conf "CONFIG_AUDIO_$AUDIO" || "$B/pyvenv/bin/meson" configure "$B" -D$AUDIO=enabled -Daudio_drv_list=$AUDIO
fi
JOBS=$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 4)
ninja -C "$B" -j "$JOBS" qemu-system-arm$EXE qemu-img$EXE qemu-io$EXE
# Replace (rm + cp), never overwrite in place: macOS kills a signed binary whose file was modified.
for t in qemu-system-arm qemu-img qemu-io; do
  rm -f "$ROOT/bin/$t$EXE"; cp "$B/$t$EXE" "$ROOT/bin/$t$EXE"
done
echo "QEMU built: $ROOT/bin/qemu-system-arm"

#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# synemu3 installer (macOS on Apple silicon or Intel; Linux x86-64 or arm64 with apt, X11 or Xvfb).
#
#   ./install.sh /path/to/NU5T-14G381-AE.tar.gz     (or the folder that contains it, e.g. your USB update folder)
#
# 1. checks the tools needed to build (and offers to install missing Homebrew or apt packages),
# 2. downloads and builds QEMU 11.1.2 with the synemu3 board patch (bin/qemu-system-arm),
# 3. builds the display renderer (bin/glhost),
# 4. builds the unit's disk and boot images from your firmware package (prepare.py, output in out/).
# Steps that are already done are skipped; run it again after updating synemu3.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$PWD
FW=${1:-}

red() { printf '\033[31m%s\033[0m\n' "$*"; }
ok() { printf '  \033[32mok\033[0m  %s\n' "$*"; }
bad() { printf '  \033[31m--\033[0m  %s\n' "$*"; }
die() { red "$*"; exit 1; }

OS=$(uname -s)
[[ $OS == Darwin || $OS == Linux ]] || die "synemu3 runs on macOS and Linux (Windows: use the Windows package, see README.md)."

echo "Checking build requirements"
missing=0
if [[ $OS == Darwin ]]; then
  if xcode-select -p >/dev/null 2>&1 && command -v clang >/dev/null; then ok "Xcode command line tools ($(clang --version | head -1))"
  else bad "Xcode command line tools: run  xcode-select --install"; missing=1; fi
fi

if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
  ok "Python $(python3 -c 'import platform; print(platform.python_version())')"
else bad "Python 3.8 or newer (python3)"; missing=1; fi

if [[ $OS == Darwin ]]; then
  for t in curl patch shasum; do
    if command -v $t >/dev/null; then ok "$t"; else bad "$t"; missing=1; fi
  done

  BREW_PKGS=(glib pixman dtc pkgconf ninja lld libslirp libusb)
  need_brew=()
  if command -v brew >/dev/null; then
    for p in "${BREW_PKGS[@]}"; do
      if brew list --versions "$p" >/dev/null 2>&1; then ok "$p (Homebrew)"; else bad "$p (Homebrew)"; need_brew+=("$p"); fi
    done
  else
    bad "Homebrew (https://brew.sh), needed for: ${BREW_PKGS[*]}"; missing=1
  fi
  [[ $missing == 0 ]] || die "Install the missing tools above, then run ./install.sh again."

  if (( ${#need_brew[@]} )); then
    echo
    read -r -p "Install the missing Homebrew packages (${need_brew[*]}) now? [y/N] " yn
    [[ $yn == [yY]* ]] || die "Install them with:  brew install ${need_brew[*]}"
    brew install "${need_brew[@]}"
  fi
  export PATH="$(brew --prefix)/bin:$(brew --prefix lld)/bin:$PATH"
  export PKG_CONFIG_PATH="$(brew --prefix)/lib/pkgconfig:${PKG_CONFIG_PATH:-}"
else
  # Debian / Ubuntu package names; on other distributions install the equivalents by hand.
  # tool:package pairs, then pkg-config module:package pairs
  TOOLS=(curl:curl patch:patch sha256sum:coreutils cc:gcc clang:clang ld.lld:lld ninja:ninja-build pkg-config:pkg-config
         bzip2:bzip2 xz:xz-utils Xvfb:xvfb)
  MODS=(glib-2.0:libglib2.0-dev pixman-1:libpixman-1-dev slirp:libslirp-dev libusb-1.0:libusb-1.0-0-dev libpulse:libpulse-dev
        gl:libgl-dev x11:libx11-dev xi:libxi-dev)
  need_apt=()
  python3 -c 'import venv, ensurepip' 2>/dev/null && ok "python3 venv" || { bad "python3 venv"; need_apt+=(python3-venv); }
  for tp in "${TOOLS[@]}"; do
    if command -v "${tp%%:*}" >/dev/null; then ok "${tp%%:*}"; else bad "${tp%%:*} (${tp#*:})"; need_apt+=("${tp#*:}"); fi
  done
  for mp in "${MODS[@]}"; do
    if pkg-config --exists "${mp%%:*}" 2>/dev/null; then ok "${mp%%:*}"; else bad "${mp%%:*} (${mp#*:})"; need_apt+=("${mp#*:}"); fi
  done
  # freeglut ships no pkg-config file on older releases: look for its header
  if printf '#include <GL/glut.h>\n' | cc -E -x c - >/dev/null 2>&1; then ok "GLUT"; else bad "GLUT (freeglut3-dev)"; need_apt+=(freeglut3-dev); fi
  # video (optional): glhost loads FFmpeg's libavcodec 58 to 62 at run time; the package name carries the version.
  # grep without -q: it must read all of ldconfig's output, or ldconfig dies of SIGPIPE and fails the pipe (pipefail)
  opt_apt=()
  if { ldconfig -p || /sbin/ldconfig -p; } 2>/dev/null | grep -E 'libavcodec\.so\.(5[89]|6[0-2]) ' >/dev/null; then
    ok "libavcodec (video)"
  else
    avc=
    if command -v apt-cache >/dev/null; then
      for v in 62 61 60 59 58; do     # one apt can install, not only one it has heard of
        apt-cache policy "libavcodec$v" 2>/dev/null | grep 'Candidate: [^( ]' >/dev/null && { avc=libavcodec$v; break; }
      done
    fi
    if [[ -n $avc ]]; then bad "libavcodec (optional, for video such as the start-up animation: $avc)"; opt_apt+=("$avc")
    else bad "libavcodec (optional, for video such as the start-up animation: install FFmpeg's libavcodec 58 to 62)"; fi
  fi
  [[ $missing == 0 ]] || die "Install the missing tools above, then run ./install.sh again."
  if (( ${#need_apt[@]} )); then
    command -v apt-get >/dev/null || die "Install the missing packages above (Debian/Ubuntu names), then run ./install.sh again."
    echo
    read -r -p "Install the missing packages (${need_apt[*]} ${opt_apt[*]}) with sudo apt-get now? [y/N] " yn || yn=
    [[ $yn == [yY]* ]] || die "Install them with:  sudo apt-get install ${need_apt[*]} ${opt_apt[*]}"
    # wait up to 15 minutes for another apt: a new Ubuntu installs its updates in the background
    sudo apt-get -o DPkg::Lock::Timeout=900 install -y "${need_apt[@]}" "${opt_apt[@]}"
  elif (( ${#opt_apt[@]} )); then
    echo
    read -r -p "Install ${opt_apt[*]} (optional, for video) with sudo apt-get now? [y/N] " yn || yn=
    if [[ $yn == [yY]* ]]; then sudo apt-get -o DPkg::Lock::Timeout=900 install -y "${opt_apt[@]}"
    else echo "Not installed: the unit runs without it, but skips the start-up animation."; fi
  fi
fi

echo
# up to v0.18 this script did not ask for libusb: such a QEMU has no usb-host, and no phone can be connected (Android Auto)
usb_host() { bin/qemu-system-arm -device help 2>/dev/null | grep '"usb-host"' >/dev/null; }
if [[ -x bin/qemu-system-arm && -x bin/qemu-img && -x bin/qemu-io &&
      ! qemu/synemu3-qemu-11.1.2.patch -nt bin/qemu-system-arm && ! qemu/build.sh -nt bin/qemu-system-arm ]] && usb_host; then
  ok "QEMU already built (delete bin/qemu-system-arm to rebuild)"
else
  echo "Building QEMU (downloads the QEMU 11.1.2 source from download.qemu.org, about 140 MB, plus a few small Python build packages from PyPI; takes a few minutes)"
  bash qemu/build.sh
fi

echo
echo "Building the display renderer"
bash src/glhost/build.sh

echo
if [[ -z $FW ]]; then
  if [[ -f out/QNX-IFS-emu && -f out/emmc.qcow2 ]]; then
    ok "firmware images already prepared (pass the firmware path to rebuild them)"
    echo "Building the guest libraries"               # the next start puts them into the boot image
    bash src/shim/build.sh >/dev/null
  else
    die "Now run:  ./install.sh /path/to/NU5T-14G381-AE.tar.gz   (see README.md, \"Firmware\")"
  fi
else
  python3 prepare.py "$FW"
fi

ls media/*.wav media/*.mp3 media/*.ogg >/dev/null 2>&1 || python3 tools/demo_tunes.py
echo
echo "Installed. Start the emulator and its web interface:"
echo "  ./start.sh && ./web.sh"

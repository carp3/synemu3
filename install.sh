#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# synemu3 installer (macOS on Apple silicon or Intel; Linux support is planned).
#
#   ./install.sh /path/to/NU5T-14G381-AE.tar.gz     (or the folder that contains it, e.g. your USB update folder)
#
# 1. checks the tools needed to build (and offers to install missing Homebrew packages),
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

[[ $(uname -s) == Darwin ]] || die "synemu3 currently supports macOS only (Linux is planned)."

echo "Checking build requirements"
missing=0
if xcode-select -p >/dev/null 2>&1 && command -v clang >/dev/null; then ok "Xcode command line tools ($(clang --version | head -1))"
else bad "Xcode command line tools: run  xcode-select --install"; missing=1; fi

if command -v python3 >/dev/null && python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))'; then
  ok "Python $(python3 -c 'import platform; print(platform.python_version())')"
else bad "Python 3.8 or newer (python3)"; missing=1; fi

for t in curl patch shasum; do
  if command -v $t >/dev/null; then ok "$t"; else bad "$t"; missing=1; fi
done

BREW_PKGS=(glib pixman dtc pkgconf ninja lld libslirp)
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

echo
if [[ -x bin/qemu-system-arm && -x bin/qemu-img && -x bin/qemu-io &&
      ! qemu/synemu3-qemu-11.1.2.patch -nt bin/qemu-system-arm && ! qemu/build.sh -nt bin/qemu-system-arm ]]; then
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

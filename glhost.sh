#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start the host GL renderer the guest talks to. GLHOST_SHOW=1 opens a window with the unit's display, GLHOST_SHOW=0
# hides it (default: hidden on macOS and Windows, shown on a Linux desktop); the web UI shows it either way.
cd "$(dirname "$0")"; mkdir -p out/logs out/glctl
rm -f out/glbridge.sock
ENVS=(GLHOST_SOCK=$PWD/out/glbridge.sock GLHOST_FRAME=$PWD/out/glctl/frame.bin GLHOST_CTL=$PWD/out/glctl GLHOST_W=800 GLHOST_H=480)
# WSL: Mesa draws on the CPU there unless told to use Windows' graphics card. GALLIUM_DRIVER=llvmpipe: the CPU again.
if [[ -e /dev/dxg && -e /usr/lib/wsl/lib/libd3d12.so ]]; then export GALLIUM_DRIVER=${GALLIUM_DRIVER:-d3d12}; fi
# Linux without a display (a server, SSH): render into a virtual X server; the web UI shows the screen. This script
# starts Xvfb itself and stays as the parent, so the server goes away with glhost even when stop.sh kills glhost
# (xvfb-run would be killed along with it, by its command line, and leave its server behind).
if [[ $(uname -s) == Linux && -z ${DISPLAY:-} ]]; then
  command -v Xvfb >/dev/null || { echo "no X display and no Xvfb: install xvfb or set DISPLAY" >&2; exit 1; }
  exec 3< <(Xvfb -displayfd 1 -screen 0 1024x768x24 -nolisten tcp 2>/dev/null & echo "pid $!")
  for _ in 1 2; do read -r l <&3; [[ $l == pid* ]] && XPID=${l#pid } || XNUM=$l; done   # Xvfb prints its display
  [[ -n $XNUM ]] || { echo "Xvfb did not start" >&2; exit 1; }
  trap 'kill $XPID 2>/dev/null' EXIT
  trap 'kill $GPID 2>/dev/null; exit' TERM INT HUP
  env "${ENVS[@]}" DISPLAY=":$XNUM" GLHOST_SHOW=0 "$PWD/bin/glhost" "$@" & GPID=$!
  wait $GPID
  exit
fi
exec env "${ENVS[@]}" "$PWD/bin/glhost" "$@"

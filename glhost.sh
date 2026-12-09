#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start the host GL renderer the guest talks to. Set GLHOST_SHOW=1 for a window with the unit's display
# (the web UI shows it either way).
cd "$(dirname "$0")"; mkdir -p out/logs out/glctl
rm -f out/glbridge.sock
GLHOST_SOCK=$PWD/out/glbridge.sock GLHOST_FRAME=$PWD/out/glctl/frame.bin GLHOST_CTL=$PWD/out/glctl GLHOST_W=800 GLHOST_H=480 \
  exec "$PWD/bin/glhost" "$@"

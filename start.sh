#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start (or restart) the emulator: glhost (display), QEMU (the unit), VMCU stand-in (the car). Logs in out/logs/.
# Then open the web interface with ./web.sh. Options are passed to vmcu.py (e.g. --ign run).
cd "$(dirname "$0")"
HERE=$PWD
[[ -f out/QNX-IFS-emu && -f out/ford-emmc.raw ]] || { echo "not prepared yet: run ./install.sh (or python3 prepare.py)"; exit 1; }
./stop.sh ${BOOT_HARD:+--hard}        # graceful power-down of a running unit first, so its settings are saved
mkdir -p out/logs
(./glhost.sh > out/logs/glhost.log 2>&1 &)
(python3 -u "$HERE/wilink.py" ${WILINK_TRACE:+--trace} > out/logs/wilink.log 2>&1 &); sleep 2
(python3 -I "$HERE/run.py" > out/qemu.out 2>&1 &); sleep 1
(python3 -u "$HERE/vmcu.py" "$@" > out/logs/vmcu.log 2>&1 &)
echo started

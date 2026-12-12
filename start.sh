#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start (or restart) the emulator: glhost (display), QEMU (the unit), VMCU stand-in (the car). Logs in out/logs/.
# Then open the web interface with ./web.sh. Options are passed to vmcu.py (e.g. --ign run).
cd "$(dirname "$0")"
HERE=$PWD
[[ -f out/QNX-IFS-emu && -f out/ford-emmc.raw ]] || { echo "not prepared yet: run ./install.sh (or python3 prepare.py)"; exit 1; }
./stop.sh ${BOOT_HARD:+--hard}        # graceful power-down of a running unit first, so its settings are saved
mkdir -p out/logs
[[ -f out/state.qcow2 && ! -f out/state.new ]] || NEW=1          # new unit (run.py creates and marks its state)
(./glhost.sh > out/logs/glhost.log 2>&1 &)
(python3 -u "$HERE/wilink.py" ${WILINK_TRACE:+--trace} > out/logs/wilink.log 2>&1 &); sleep 2
(python3 -I "$HERE/run.py" > out/qemu.out 2>&1 &); sleep 1
(python3 -u "$HERE/vmcu.py" "$@" > out/logs/vmcu.log 2>&1 &)
echo started
# A new unit (run.py wrote out/state.new) only shows its HMI from its second boot on: let the first boot set the unit
# up, power it off cleanly and start it again (synemu.py does the same on Windows).
if [[ -n $NEW && -z $SYNEMU_NO_FIRSTBOOT ]]; then
  for _ in $(seq 90); do [[ -f out/state.new ]] && break; sleep 2; done   # run.py marks a new unit
fi
if [[ -f out/state.new && -z $SYNEMU_NO_FIRSTBOOT ]]; then
  echo "new unit: it boots once to set itself up, then restarts by itself (a few minutes)"
  t=0
  until grep -q HMI_61441 out/logs/glhost.log 2>/dev/null || (( t > 1800 )); do sleep 5; t=$((t + 5)); done
  sleep "${FIRSTBOOT_SETTLE:-90}"
  ./stop.sh                            # clean power-off keeps the state; otherwise it is discarded and set up again
  (( ${FIRSTBOOT_TRY:-0} >= 2 )) && export SYNEMU_NO_FIRSTBOOT=1
  FIRSTBOOT_TRY=$(( ${FIRSTBOOT_TRY:-0} + 1 )) exec ./start.sh "$@"
fi

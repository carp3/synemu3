#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start (or restart) the emulator: glhost (display), QEMU (the unit), VMCU stand-in (the car). Logs in out/logs/.
# Then open the web interface with ./web.sh. Options are passed to vmcu.py (e.g. --ign run).
cd "$(dirname "$0")"
HERE=$PWD
[[ -f out/QNX-IFS-emu && -f out/ford-emmc.raw ]] || { echo "not prepared yet: run ./install.sh (or python3 prepare.py)"; exit 1; }
[[ -f config/features.json ]] || python3 -I features.py menu || exit 1     # first launch: sound, Wi-Fi
./stop.sh ${BOOT_HARD:+--hard}        # graceful power-down of a running unit first, so its settings are saved
mkdir -p out/logs
[[ -f out/state.qcow2 && ! -f out/state.new ]] || NEW=1          # new unit (run.py creates and marks its state)
(./glhost.sh > out/logs/glhost.log 2>&1 &)
if python3 -I features.py get wifi; then (python3 -u "$HERE/wilink.py" ${WILINK_TRACE:+--trace} > out/logs/wilink.log 2>&1 &); fi; sleep 2
(python3 -I "$HERE/run.py" > out/qemu.out 2>&1 &); sleep 1
(python3 -u "$HERE/vmcu.py" "$@" > out/logs/vmcu.log 2>&1 &)
echo started
# A new unit only shows its HMI from its second boot on: let the first boot set it up, power it off cleanly and start it
# again (firstboot.py says how it knows; synemu.py does the same on Windows). stop.sh ends the wait.
fb() { python3 -I "$HERE/firstboot.py" "$@"; }
if [[ -n $NEW && -z $SYNEMU_NO_FIRSTBOOT ]]; then
  try=${FIRSTBOOT_TRY:-1}
  fb say "setting up the new unit (try $try of 3); it restarts by itself when done"
  fb setup; r=$?
  if (( r == 0 )); then ./stop.sh       # a clean power-off keeps the state, otherwise it is discarded
  elif (( r == 1 )); then ./stop.sh --hard
  else exit; fi
  if (( r == 0 )) && [[ -f out/state.qcow2 ]]; then
    for again in 1 0; do
      SYNEMU_NO_FIRSTBOOT=1 ./start.sh "$@"; fb say "set up: the unit is starting"
      fb screen; r=$?
      (( r == 1 )) || { fb say; exit; }
      (( again )) && ./stop.sh
    done
    fb say "The unit is set up but its screen stays black. Logs: $HERE/out/logs"; exit 1
  fi
  if (( try >= 3 )); then
    fb say "The unit could not be set up (3 tries). It is off and unchanged; start it to try again. Logs: $HERE/out/logs"; exit 1
  fi
  FIRSTBOOT_TRY=$((try + 1)) exec ./start.sh "$@"
fi

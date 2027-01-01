#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Start (or restart) the emulator: glhost (display), QEMU (the unit), VMCU stand-in (the car). Logs in out/logs/.
# Then open the web interface with ./web.sh. Options are passed to vmcu.py (e.g. --ign run).
cd "$(dirname "$0")"
HERE=$PWD
[[ -f out/QNX-IFS-emu && -f out/ford-emmc.raw ]] || { echo "not prepared yet: run ./install.sh (or python3 prepare.py)"; exit 1; }
[[ -f config/features.json ]] || python3 -I features.py menu || exit 1     # first launch: sound, Wi-Fi, performance mode on Linux
./stop.sh ${BOOT_HARD:+--hard}        # graceful power-down of a running unit first, so its settings are saved
mkdir -p out/logs
[[ -f out/state.qcow2 && ! -f out/state.new ]] || NEW=1          # new unit (run.py creates and marks its state)
(./glhost.sh > out/logs/glhost.log 2>&1 &)
if python3 -I features.py get wifi; then (python3 -u "$HERE/wilink.py" ${WILINK_TRACE:+--trace} > out/logs/wilink.log 2>&1 &); fi
# SYNEMU_BT=own: you run bluetooth.py yourself, as root with --adapter N
if [[ $SYNEMU_BT != own ]] && python3 -I features.py get bluetooth; then (python3 -u "$HERE/bluetooth.py" > out/logs/bluetooth.log 2>&1 &); fi
if python3 i2c.py claims > /dev/null; then (python3 -u "$HERE/i2c.py" > out/logs/i2c.log 2>&1 &); fi; sleep 2
(python3 -I "$HERE/run.py" > out/qemu.out 2>&1 &); sleep 1
(python3 -u "$HERE/vmcu.py" "$@" > out/logs/vmcu.log 2>&1 &)
echo started
# A new unit: follow its first boot; one that goes wrong starts over with a clean unit, up to three times (firstboot.py
# says how it knows; synemu.py does the same on Windows). stop.sh ends the wait.
fb() { python3 -I "$HERE/firstboot.py" "$@"; }
if [[ -n $NEW && -z $SYNEMU_NO_FIRSTBOOT ]]; then
  try=${FIRSTBOOT_TRY:-1}; t0=$SECONDS
  fb say "setting up the new unit (try $try of 3); its screen appears when it is done"
  fb setup; r=$?
  if (( r == 0 )); then
    fb say; echo "the unit is ready"
    (python3 -I "$HERE/firstboot.py" settle $((SECONDS - t0)) >/dev/null 2>&1 &)
  elif (( r == 1 )); then
    ./stop.sh --hard                    # discards the state of a new unit
    if (( try >= 3 )); then
      fb say "The unit could not be set up (3 tries). It is off and unchanged; start it to try again. Logs: $HERE/out/logs"; exit 1
    fi
    FIRSTBOOT_TRY=$((try + 1)) exec ./start.sh "$@"
  fi
fi

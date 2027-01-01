#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Stop the emulator (QEMU guest, glhost, VMCU stand-in) started from this folder.
# By default the unit is shut down the way the car does it: the VMCU stand-in sends the power-down request, the
# firmware closes its apps and saves its settings (HMI choices, clock, region data), then asks the VMCU to cut power
# and the stand-in quits QEMU. Killing QEMU directly loses everything written since boot.
#   ./stop.sh          graceful shutdown (about 2-3 minutes), falls back to a hard stop after STOP_TIMEOUT seconds
#   ./stop.sh --hard   kill immediately (unsaved settings are lost)
cd "$(dirname "$0")"
HERE=$PWD
TIMEOUT=${STOP_TIMEOUT:-300}
QEMU_PAT="$HERE/out/shell.sock"          # unique to the QEMU started by run.py from this folder
VMCU_PAT="$HERE/vmcu.py"
GL_PAT="$HERE/bin/glhost"
WL_PAT="$HERE/wilink.py"
BT_PAT="$HERE/bluetooth.py"
I2C_PAT="$HERE/i2c.py"
running() { pgrep -f "$1" >/dev/null; }
pkill -f "$HERE/firstboot.py" && rm -f out/setup_status   # start.sh waiting for a new unit: no longer wanted
if [[ "$1" != "--hard" ]] && running "$VMCU_PAT" && running "$QEMU_PAT"; then
  # A pending change to Normal must still allow the running Lite unit to finish.
  if [[ -z "${STOP_TIMEOUT:-}" ]] && python3 -I features.py running-lite; then TIMEOUT=1230; fi
  state=$(cat out/vmcu_power 2>/dev/null)
  # link up AND a frame from the unit in the last 10 s (a crashed unit can leave the link flag set but go silent)
  # the link drops for a few seconds now and then (teardown and set-up again): give it up to a minute to return
  for _ in $(seq 30); do
    link=$(python3 -c "import json,time;d=json.load(open('out/can_state.json'));print(bool(d.get('link')) and time.time()-d.get('last_rx',0)<10)" 2>/dev/null)
    [[ "$link" == "True" ]] && break; sleep 2
  done
  if [[ "$link" != "True" ]]; then echo "VMCU link is down: the unit cannot be asked to shut down, hard stop"
  elif [[ "$state" != "off" ]]; then
    echo "shutting down the unit (state: ${state:-unknown}); ./stop.sh --hard skips this"
    echo shutdown > out/vmcu_cmd
    t=0
    while running "$QEMU_PAT" && (( t < TIMEOUT )); do sleep 2; t=$((t + 2)); done
    if running "$QEMU_PAT"; then echo "no power-off after ${TIMEOUT}s: hard stop"
    else echo "unit powered off after ${t}s"; fi
  fi
fi
pkill -f "$QEMU_PAT"; pkill -f "$GL_PAT"; pkill -f "$VMCU_PAT"; pkill -f "$WL_PAT"; pkill -f "$I2C_PAT"; pkill -f "$BT_PAT" 2>/dev/null; sleep 2   # bluetooth.py --adapter runs as root and stays
# A new unit keeps its state only once it has run for a while (firstboot.py settle) or after a clean power-off (vmcu.py);
# both remove out/state.new. A first boot cut short leaves /fs/rwdata half set up and the unit black at every later start.
if [[ -f out/state.new ]]; then rm -f out/state.qcow2 out/state.new; echo "first boot was cut short: the next start begins anew"; fi
echo stopped

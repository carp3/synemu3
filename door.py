#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""door.py [open|close|toggle|state] - drive the driver-door GPIO (GPIO6 bit 30) through the QEMU monitor.
Opening the door makes ANI_QuickAnimationPlayer play the welcome animation (DoorIN/DoorLOOP)."""
import os, socket, sys, time
mon = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out', 'monitor.sock')
def hmp(cmd):
    s = socket.socket(socket.AF_UNIX); s.connect(mon); s.settimeout(0.5)
    def rd():
        b = b''
        try:
            while True:
                d = s.recv(4096)
                if not d: break
                b += d
        except socket.timeout: pass
        return b.decode(errors='replace')
    rd(); s.sendall((cmd + '\n').encode()); time.sleep(0.3); out = rd(); s.close()
    lines = [l for l in out.replace('\r', '').split('\n') if l and '\x1b' not in l and not l.startswith('(qemu)')]
    return lines[-1] if lines else ''
what = sys.argv[1] if len(sys.argv) > 1 else 'state'
if what == 'toggle': what = 'close' if hmp('qom-get /machine door-open') == 'true' else 'open'
if what in ('open', 'close'):
    hmp('qom-set /machine door-open ' + ('on' if what == 'open' else 'off'))          # GPIO6.30 (animation player)
    open(os.path.join(os.path.dirname(mon), 'vmcu_door'), 'w').write('open' if what == 'open' else 'closed')  # 0x3B3 DrStatDrv
print('door', 'open' if hmp('qom-get /machine door-open') == 'true' else 'closed')

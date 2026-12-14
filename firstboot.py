#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""firstboot.py: follow a new unit through its set-up (used by synemu.py and start.sh).

A new unit draws two frames in its first boot and stays black; it shows its HMI from the second boot on. So it boots
once, is powered off cleanly and started again. How long the first boot takes depends on the PC, so nothing here goes
by the clock alone. The first boot is done when
  - the HMI process runs (glhost.log),
  - the VMCU link is up and the unit has had its AsBuilt answered (out/can_state.json, written by vmcu.py), and
  - it has stayed so for a while: 90 s, longer on a PC that took longer to get here (FIRSTBOOT_SETTLE overrides).

  firstboot.py setup    wait for that;                       exit status 0 = done, 1 = never got there, 2 = stopped
  firstboot.py screen   wait until the HMI draws its screens; same exit status
  firstboot.py say TEXT tell the user (terminal and web interface: out/setup_status); no text = set-up is over"""
import json, os, sys, time
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
STATUS = os.path.join(OUT, 'setup_status')
DONE, FAILED, STOPPED = 0, 1, 2
PACED = os.name == 'nt' and os.environ.get('SYNEMU_WINDOWS_PACED') == '1'   # hostipc.py: everything takes longer
LOGPOS = int(os.environ.get('FIRSTBOOT_LOGPOS', '0'))        # glhost.log is appended to on Windows: this boot starts here


def say(text=''):
    if text: print(text, flush=True)
    try:
        with open(STATUS, 'w') as f: f.write(text)
    except OSError: pass


def drew(what):
    try:
        with open(os.path.join(OUT, 'logs', 'glhost.log'), 'rb') as f:
            f.seek(LOGPOS); return what in f.read()
    except OSError: return False


class Watch:
    """the VMCU stand-in's view of the unit. It writes can_state.json twice a second while it runs."""
    def __init__(self): self.t0 = self.last = time.time(); self.s = {}
    def read(self):
        try:
            with open(os.path.join(OUT, 'can_state.json')) as f: self.s = json.load(f)
        except (OSError, ValueError): pass
        # A failed read means nothing: on Windows the file can't be opened while vmcu.py replaces it. Keep the last news.
        s = self.s; now = time.time(); t = s.get('t', 0)
        fresh = t > self.t0 and now - t < 15
        if fresh: self.last = t
        self.stopped = now - self.last > 300        # vmcu.py gone: somebody stopped the unit (stop ends us itself)
        self.link = fresh and bool(s.get('link')) and now - s.get('last_rx', 0) < 10
        self.asbuilt = fresh and bool(s.get('asbuilt'))
        return self


def setup(limit=3600, hmi_limit=1800, link_limit=600):
    if PACED: limit, hmi_limit, link_limit = 3 * limit, 3 * hmi_limit, 3 * link_limit
    w = Watch(); hmi_at = ready_at = None; settle = 0
    while time.time() - w.t0 < limit:
        time.sleep(2); w.read(); now = time.time()
        if w.stopped: return STOPPED
        if hmi_at is None and drew(b'HMI_61441'): hmi_at = now
        if hmi_at and w.link and w.asbuilt:
            if ready_at is None:
                ready_at = now
                settle = float(os.environ.get('FIRSTBOOT_SETTLE') or (360 if PACED else max(90, min(300, now - w.t0))))
            if now - ready_at >= settle: return DONE
        else:
            ready_at = None
            if now - (hmi_at or w.t0) > (link_limit if hmi_at else hmi_limit): break
    print('the unit did not finish its first boot: ' + ', '.join(
        f'{n} {"yes" if v else "NO"}' for n, v in (('HMI process', hmi_at), ('VMCU link', w.link), ('AsBuilt', w.asbuilt))), flush=True)
    return FAILED


def screen(limit=1200 * (3 if PACED else 1)):
    w = Watch()
    while time.time() - w.t0 < limit:                         # the third frame is the first one after the black screen
        if drew(b'eglSwapBuffers 3'): return DONE
        time.sleep(2)
        if w.read().stopped: return STOPPED
    return FAILED


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['setup']: sys.exit(setup())
    if a[:1] == ['screen']: sys.exit(screen())
    if a[:1] == ['say']: say(' '.join(a[1:]))
    else: sys.exit(__doc__)

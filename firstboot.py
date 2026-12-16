#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""firstboot.py: follow a new unit through its set-up (used by synemu.py and start.sh).

The first boot of a new unit takes longer than later ones, and a boot that went wrong has to start over with a clean
unit. How long it takes depends on the PC, so nothing here goes by the clock alone. The unit is ready when
  - the HMI draws its screens (glhost.log; a black boot stops after two frames),
  - the VMCU link is up and the unit has had its AsBuilt answered (out/can_state.json, written by vmcu.py).
Once it has stayed so for a while (90 s, longer on a PC that took longer to get here; FIRSTBOOT_SETTLE overrides), the
unit is no longer new: out/state.new goes, and from then on even a hard stop keeps its state.

  firstboot.py setup    wait until the unit is ready;        exit status 0 = done, 1 = never got there, 2 = stopped
  firstboot.py settle   wait until it has stayed ready for a while, then remove out/state.new
  firstboot.py say TEXT tell the user (terminal and web interface: out/setup_status); no text = set-up is over"""
import json, os, sys, time
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
STATUS = os.path.join(OUT, 'setup_status')
NEW = os.path.join(OUT, 'state.new')                         # run.py: the unit's state was made at this start
DONE, FAILED, STOPPED = 0, 1, 2
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # also run directly with python3 -I
import features
PACED = features.paced(features.load())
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


def ready(w): return w.link and w.asbuilt and drew(b'eglSwapBuffers 3')


def setup(hmi_limit=1800, ready_limit=900):
    if PACED: hmi_limit, ready_limit = 3 * hmi_limit, 3 * ready_limit
    w = Watch(); hmi_at = None
    while True:
        time.sleep(2); w.read(); now = time.time()
        if w.stopped: return STOPPED
        if hmi_at is None and drew(b'HMI_61441'): hmi_at = now
        if ready(w): return DONE
        if now - (hmi_at or w.t0) > (ready_limit if hmi_at else hmi_limit): break
    print('the unit did not finish its first boot: ' + ', '.join(f'{n} {"yes" if v else "NO"}' for n, v in (
        ('HMI process', hmi_at), ('screen', drew(b'eglSwapBuffers 3')), ('VMCU link', w.link), ('AsBuilt', w.asbuilt))), flush=True)
    return FAILED


def settle(took=0, limit=3600):
    """took: the seconds setup() needed"""
    need = float(os.environ.get('FIRSTBOOT_SETTLE') or (360 if PACED else max(90, min(300, took))))
    w = Watch(); since = None
    while time.time() - w.t0 < limit:
        time.sleep(2); w.read()
        if w.stopped: return STOPPED
        since = (since or time.time()) if ready(w) else None
        if since and time.time() - since >= need:
            try: os.remove(NEW)
            except OSError: pass
            return DONE
    return FAILED                                             # still new: a clean power-off keeps the state, too


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['setup']: sys.exit(setup())
    if a[:1] == ['settle']: sys.exit(settle(float(a[1]) if a[1:] else 0))
    if a[:1] == ['say']: say(' '.join(a[1:]))
    else: sys.exit(__doc__)

# SPDX-License-Identifier: GPL-2.0-or-later
"""climate.py: the car's climate control module (dual zone, heated seats, steering wheel and windscreen).

There is one state. SYNC's Climate screen changes it with the button codes it sends (CAN-IL signal 0x365: the code, then 0),
the panel on the Unit page with the names in ACTIONS; both see the result, SYNC as the frames 0x360 and 0x361. vmcu.py sends
these and keeps the state in out/climate.json. The codes and bits were found by tapping each button and changing each bit on
an emulated unit. They belong to cars of the CGEA 1.3 generation, which the emulated car is; older ones use other frames.
What the module does with a button (what AUTO sets, what ends it) is our own simple version, not taken from a car."""
import json, os, time

LO, HI = 15.0, 30.0                                    # deg C; the ends show as LO and HI
FAN_MAX = 7
AUTO_FAN = {1: 2, 2: 3, 3: 5}                          # AUTO level (the three bars under the word) -> blower
# what SYNC's buttons send on 0x365
CODES = {1: 'panel', 3: 'floor', 5: 'ac', 6: 'dual', 7: 'left+', 8: 'left-', 9: 'right+', 10: 'right-', 11: 'fan+', 12: 'fan-',
         13: 'auto', 14: 'max_ac', 15: 'recirc', 18: 'windscreen_heat', 19: 'defrost', 22: 'rear_defrost', 23: 'power',
         25: 'max_defrost', 26: 'seat_left', 27: 'seat_right', 30: 'wheel'}
ACTIONS = frozenset(CODES.values())
START = {'power': True, 'left': 21.0, 'right': 21.0, 'dual': False, 'fan': 3, 'auto': 2, 'ac': True, 'recirc': False,
         'defrost': False, 'panel': True, 'floor': False, 'max_ac': False, 'max_defrost': False, 'rear_defrost': False,
         'windscreen_heat': False, 'wheel': False, 'seat_left': 0, 'seat_right': 0}
# What the driver just turned on the car's own panel (0x361 bits 4-6): SYNC shows a pop-up with the new value for a moment.
TOUCHED = {'left': 1, 'right': 2, 'fan': 3}
KEEP = ('left', 'right', 'dual', 'fan', 'auto', 'ac', 'recirc', 'defrost', 'panel', 'floor')      # what "max" gives back


class Climate:
    def __init__(self, path=None):
        self.path = path; self.s = dict(START); self.before = None; self.code = 0; self.touched = 0; self.until = 0.0
        try:
            with open(path) as f: d = json.load(f)
        except (OSError, TypeError, ValueError): d = {}
        if not isinstance(d, dict): d = {}
        for k, v in START.items():
            if type(d.get(k)) is type(v): self.s[k] = d[k]
        for k in ('left', 'right'): self.s[k] = max(LO, min(HI, round(self.s[k] * 2) / 2))
        for k, top in (('fan', FAN_MAX), ('auto', 3), ('seat_left', 3), ('seat_right', 3)): self.s[k] = max(0, min(top, self.s[k]))
        self.s['max_ac'] = self.s['max_defrost'] = False

    def save(self):
        if not self.path: return
        s = {**self.s, **(self.before or {})}
        try:
            with open(self.path + '.tmp', 'w') as f: json.dump(s, f)
            os.replace(self.path + '.tmp', self.path)
        except OSError as e: print('[vmcu] climate:', e, flush=True)

    def signal(self, value):
        """0x365 from SYNC; True if it was a button we know (a code counts once, until the 0 that follows it)"""
        new, self.code = value != self.code, value
        return bool(new and value in CODES and self.do(CODES[value]))

    def panel(self, what, n=1):
        """a button of the car's panel: like do(), and SYNC gets to know what was turned"""
        if not self.do(what, n): return False
        self.touched = TOUCHED.get(what[:-1], 0); self.until = time.time() + 1
        return True

    def tick(self):
        """True when the frames have to change because the panel was left alone"""
        if not self.touched or time.time() < self.until: return False
        self.touched = 0; return True

    def do(self, what, n=1):
        """one press of a button; n: steps of a temperature or the blower"""
        if what not in ACTIONS: return False
        s = self.s; n = max(1, min(30, n))
        if what in ('windscreen_heat', 'wheel', 'rear_defrost'): s[what] = not s[what]                 # these work on their own
        elif what in ('seat_left', 'seat_right'): s[what] = (s[what] or 4) - 1                         # 3, 2, 1, off
        elif what == 'power':
            self.end_max(); s['power'] = not s['power']
        else:
            was_on, s['power'] = s['power'], True                                                    # any other button switches it on
            if what in ('max_ac', 'max_defrost'): self.maximum(what)
            else:
                self.end_max()
                self.button(what, n, was_on)
        self.save(); return True

    def button(self, what, n, was_on):
        s = self.s
        if what[:-1] in ('left', 'right'):
            side, step = what[:-1], n / 2 if what[-1] == '+' else -n / 2
            if side == 'right': s['dual'] = True
            s[side] = max(LO, min(HI, s[side] + step))
            if not s['dual']: s['right'] = s['left']
        elif what in ('fan+', 'fan-'):
            s['auto'] = 0; s['fan'] = max(1, min(FAN_MAX, s['fan'] + (n if what == 'fan+' else -n)))
        elif what == 'auto':
            s['auto'] = s['auto'] % 3 + 1 if s['auto'] and was_on else s['auto'] or 2
            s.update(fan=AUTO_FAN[s['auto']], ac=True, recirc=False, defrost=False, panel=True, floor=False)
        elif what == 'dual':
            s['dual'] = not s['dual']
            if not s['dual']: s['right'] = s['left']
        elif what in ('ac', 'recirc'): s[what] = not s[what]
        else:                                          # where the air goes: one of the three stays on
            if s['auto']: s.update(auto=0, defrost=False, panel=False, floor=False)         # AUTO's own choice was not shown
            s[what] = not s[what]
            if not (s['defrost'] or s['panel'] or s['floor']): s[what] = True

    def maximum(self, what):
        s = self.s; again = s[what]; self.end_max()
        if again: return
        self.before = {k: s[k] for k in KEEP}; s[what] = True
        s.update(auto=0, fan=FAN_MAX, ac=True, recirc=what == 'max_ac', defrost=what == 'max_defrost', panel=what == 'max_ac', floor=False)
        if what == 'max_ac': s['left'] = s['right'] = LO

    def end_max(self):
        if self.before: self.s.update(self.before)
        self.before = None; self.s['max_ac'] = self.s['max_defrost'] = False

    def shown(self):
        """the state as the displays show it: in AUTO the module picks blower speed and air direction, so neither is lit"""
        return {**self.s, 'fan': 0, 'defrost': False, 'panel': False, 'floor': False} if self.s['auto'] else dict(self.s)

    def frames(self, celsius=True):
        """{CAN ID: record} for SYNC. Button lights: 0 off, 1 on. Temperatures are the text of the display."""
        s = self.shown(); on = s['power']; a = b = 0
        for bit, v in ((0, on and s['dual']), (6, on and s['ac']), (8, s['seat_left'] and s['seat_left'] + 3), (16, on),
                       (22, on and s['floor']), (28, s['wheel']), (30, s['windscreen_heat']), (34, s['max_defrost']), (36, s['max_ac']),
                       (40, on and s['recirc']), (42, s['rear_defrost']), (44, on and s['panel']), (50, on and s['defrost']),
                       (59, on and s['auto']), (61, s['seat_right'] and s['seat_right'] + 3)): a |= int(v) << bit
        b = 1 | self.touched << 4 | (s['fan'] if on else 0) << 10 | 1 << 14
        for side, digits, half in (('left', 16, 8), ('right', 32, 2)):
            t = s[side] if s['dual'] else s['left']
            if t <= LO or t >= HI: text, h = 'LO' if t <= LO else 'HI', 0
            else:
                t = t if celsius else float(int(t * 1.8 + 32.5)); text, h = '%02d' % int(t), 2 if t % 1 else 1
            b |= ord(text[0]) << digits | ord(text[1]) << digits + 8 | h << half
        return {0x360: a.to_bytes(8, 'big'), 0x361: b.to_bytes(8, 'big')}

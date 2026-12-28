#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""radio.py - FM stations of the emulated car radio (vmcu.py is the radio, the web UI's Radio page chooses the stations).

Catalogue: SYNC finds a station's logo in fm_station_logo.db, by frequency and RDS PI code. The same table, read from the
user's own firmware image (or from the running unit, which may have a newer one), tells which stations exist in which
country. It has no names: a station gets its country and PI code as its name until the user types another one.
Choice: config/radio.json, {"country": "PL", "stations": [{"freq": kHz, "pi": "3205", "name", "text", "tp"}, ..]}.
Without it the radio has the one demo station it always had."""
import json, os, sqlite3, sys, tempfile, time, unicodedata
import hostipc

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(ROOT, 'config', 'radio.json')
IMAGE = os.path.join(ROOT, 'out', 'ford-emmc.raw')
UNIT_DB = os.path.join(ROOT, 'out', 'radio_unit.db')        # copied from the running unit on request
DB_PATH = 'resources/FM/station_logo/fm_station_logo.db'    # below /fs/mp
FM_MIN, FM_MAX, STEP = 87500, 108000, 50                    # kHz
MAX_STATIONS = 60

# RDS (IEC 62106): extended country code, then the first digit of the PI code
COUNTRIES = {
    'E0': {'1': 'DE', '2': 'DZ', '3': 'AD', '4': 'IL', '5': 'IT', '6': 'BE', '7': 'RU', '8': 'PS', '9': 'AL', 'A': 'AT',
           'B': 'HU', 'C': 'MT', 'D': 'DE', 'F': 'EG'},
    'E1': {'1': 'GR', '2': 'CY', '3': 'SM', '4': 'CH', '5': 'JO', '6': 'FI', '7': 'LU', '8': 'BG', '9': 'DK', 'A': 'GI',
           'B': 'IQ', 'C': 'GB', 'D': 'LY', 'E': 'RO', 'F': 'FR'},
    'E2': {'1': 'MA', '2': 'CZ', '3': 'PL', '4': 'VA', '5': 'SK', '6': 'SY', '7': 'TN', '9': 'LI', 'A': 'IS', 'B': 'MC',
           'C': 'LT', 'D': 'RS', 'E': 'ES', 'F': 'NO'},
    'E3': {'1': 'ME', '2': 'IE', '3': 'TR', '4': 'MK', '8': 'NL', '9': 'LV', 'A': 'LB', 'C': 'HR', 'E': 'SE', 'F': 'BY'},
    'E4': {'1': 'MD', '2': 'EE', '6': 'UA', '7': 'XK', '8': 'PT', '9': 'SI', 'A': 'AM', 'C': 'GE', 'F': 'BA'}}


def country(ecc, pi): return COUNTRIES.get(ecc, {}).get(pi[:1], '')


# ---- catalogue
_CACHE = {}

def _firmware_db():
    sys.path.insert(0, os.path.join(ROOT, 'tools')); import qnx6
    with open(IMAGE, 'rb') as f:
        vol = qnx6.Volume(f, qnx6.partition(f, 177))
        try: return vol.read(vol.lookup(DB_PATH))
        finally: vol.map.close()

def rows(data):
    """[(ecc, pi, kHz)] of a fm_station_logo.db; entries that no radio could receive are left out"""
    fd, tmp = tempfile.mkstemp(suffix='.db')
    try:
        with os.fdopen(fd, 'wb') as f: f.write(data)
        db = sqlite3.connect(tmp)
        try: found = db.execute('SELECT DISTINCT ECC, STATION_ID, FREQUENCY FROM fm_station_logo').fetchall()
        finally: db.close()
    finally: os.unlink(tmp)
    out = set()
    for ecc, pi, freq in found:
        try: ecc, pi, freq = str(ecc).upper(), '%04X' % int(str(pi), 16), int(freq)
        except ValueError: continue
        if FM_MIN <= freq <= FM_MAX and freq % STEP == 0 and pi[0] != '0' and len(pi) == 4: out.add((ecc, pi, freq))
    return sorted(out)

def catalogue():
    """(source, {country: {pi: [kHz, ..]}}); source is 'unit' or 'firmware'"""
    src, path = ('unit', UNIT_DB) if os.path.exists(UNIT_DB) else ('firmware', IMAGE)
    st = os.stat(path); key = (path, st.st_mtime_ns, st.st_size)
    if _CACHE.get('key') != key:
        if src == 'unit':
            with open(UNIT_DB, 'rb') as f: data = f.read()
        else: data = _firmware_db()
        cat = {}
        for ecc, pi, freq in rows(data):
            c = country(ecc, pi)
            if c: cat.setdefault(c, {}).setdefault(pi, []).append(freq)
        _CACHE.update(key=key, cat=cat)
    return src, _CACHE['cat']

def typical(cat, c, limit=20):
    """A plausible band for a country: its most widespread stations first, one frequency each, at least 300 kHz apart"""
    out = []
    for pi, freqs in sorted(cat.get(c, {}).items(), key=lambda x: (-len(x[1]), x[0])):
        free = [f for f in freqs if all(abs(f - s['freq']) >= 300 for s in out)]
        if free: out.append({'freq': free[len(free) // 2], 'pi': pi, 'name': f'{c} {pi}', 'text': '', 'tp': False})
        if len(out) == limit: break
    return sorted(out, key=lambda s: s['freq'])


# ---- the user's choice
def plain(text, length):
    """What an RDS receiver of SYNC shows safely: ASCII, at most `length` characters"""
    text = str(text).translate(str.maketrans('łŁøØđĐß', 'lLoOdDs'))
    text = unicodedata.normalize('NFKD', text).encode('ascii', 'ignore').decode()
    return ''.join(ch if ' ' <= ch <= '~' else ' ' for ch in text)[:length]

def check(cfg):
    """A cleaned copy of a choice; ValueError with a message for the user if it cannot be used"""
    if not isinstance(cfg, dict) or not isinstance(cfg.get('stations'), list): raise ValueError('No list of stations.')
    if len(cfg['stations']) > MAX_STATIONS: raise ValueError(f'At most {MAX_STATIONS} stations.')
    out = {}
    for s in cfg['stations']:
        try: freq, pi = int(s['freq']), '%04X' % int(str(s['pi']), 16)
        except (KeyError, TypeError, ValueError): raise ValueError('A station needs a frequency and a PI code of four hex digits.')
        if not FM_MIN <= freq <= FM_MAX or freq % STEP: raise ValueError(f'{freq / 1000:g} MHz: FM goes from 87.5 to 108 MHz in steps of 0.05.')
        if len(pi) != 4 or pi == '0000': raise ValueError(f'{s["pi"]}: a PI code has four hex digits.')
        if freq in out: raise ValueError(f'Two stations on {freq / 1000:g} MHz.')
        out[freq] = {'freq': freq, 'pi': pi, 'name': plain(s.get('name') or pi, 8), 'text': plain(s.get('text') or '', 64),
                     'tp': bool(s.get('tp'))}
    c = str(cfg.get('country') or '')[:2].upper()
    return {'country': c, 'stations': [out[f] for f in sorted(out)]}

def load():
    try:
        with open(CONFIG, encoding='utf-8') as f: return check(json.load(f))
    except (OSError, ValueError): return {'country': '', 'stations': []}

def save(cfg):
    cfg = check(cfg)
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    with open(CONFIG + '.tmp', 'w', encoding='utf-8') as f: json.dump(cfg, f, indent=1)
    hostipc.replace(CONFIG + '.tmp', CONFIG)
    return cfg


# ---- the receiver in the car radio
# Frames, bytes in decoded order: 0x2D5 b0 bits 0-2 band, 3-7 PTY; b1 bit 0 and b2, b3 PI code; b1 bits 2-3 audio on;
# b4 bits 0-2 and b5 frequency (76 MHz + n * 50 kHz). 0x1E9 station name. 0x2D8 b0 bit 5 traffic programme. 0x2F5 b1
# bits 3-7 seek (1 idle, 2 running). While it seeks, a car's radio sends PI 0x1FFFF and an empty name.
# SYNC's requests: 0xEE seek (2 up, 3 down, 4/5 one step up/down, 6/7 run up/down until 1); 0xE2/0xE5/0xE6 station list
# (first, count, type); 0xEF choose entry n of that list.
PI_NONE = 0x1FFFF
SEEK_S = 0.04                                               # per 50 kHz, as in a car

class Tuner:
    def __init__(self, stations, now=time.time):
        self.now = now; self.bank = 1; self.seek = None; self.asked = {}; self.messages = []; self.text_at = 0.0
        self.freq = 0; self.changed = True; self.set(stations)

    def set(self, stations):
        """New stations on the air; the radio stays where it is if there is one"""
        self.stations = stations
        if stations and not self.station(): self.tune(stations[0]['freq'])
        self.changed = True; self.text_at = 0.0

    def station(self): return next((s for s in self.stations if s['freq'] == self.freq), None)

    def tune(self, freq):
        self.freq = min(FM_MAX, max(FM_MIN, freq)); self.seek = None; self.changed = True; self.text_at = self.now() + 0.3

    def frames(self):
        s = None if self.seek else self.station()
        pi = int(s['pi'], 16) if s else PI_NONE; n = (self.freq - 76000) // STEP
        name = s['name'].encode('ascii', 'replace')[:8].ljust(8) if s else bytes(8)
        return {0x2D5: bytes([self.bank, 0x04 | pi >> 16, pi >> 8 & 0xff, pi & 0xff, n >> 8 & 7, n & 0xff, 0, 0]),
                0x1E9: name, 0x2D8: bytes([0x20 if s and s['tp'] else 0, 0, 0x07, 0, 0, 0, 0, 0]),
                0x2F5: bytes([0, (2 if self.seek else 1) << 3, 0, 0, 0, 0, 0, 0])}

    def request(self, cid, value):
        """A signal SYNC sent"""
        if cid in (0xE2, 0xE5, 0xE6): self.asked[cid] = value
        elif cid == 0xEF and 1 <= value <= len(self.stations): self.tune(self.stations[value - 1]['freq'])
        elif cid == 0xEE:
            if value in (4, 5): self.tune(self.wrap(self.freq + (STEP if value == 4 else -STEP)))
            elif value in (2, 3, 6, 7): self.seek = {'dir': STEP if value in (2, 6) else -STEP, 'stop': value in (2, 3),
                                                     'at': self.now(), 'left': (FM_MAX - FM_MIN) // STEP + 1}; self.changed = True
            elif value == 1 and self.seek and not self.seek['stop']: self.tune(self.freq)     # SYNC sends 1 after some short presses too

    def request_end(self):
        """After all signals of one message: the three of a list request belong together"""
        a, self.asked = self.asked, {}
        if len(a) == 3 and any(a.values()): self.messages.append(self.list_message(a[0xE2] or 1, a[0xE5] or 30, a[0xE6] or 2))

    @staticmethod
    def wrap(freq): return FM_MIN if freq > FM_MAX else FM_MAX if freq < FM_MIN else freq

    def tick(self, playing):
        """Call often. True when the frames have changed."""
        t = self.now(); k = self.seek
        while k and self.seek and t - k['at'] >= SEEK_S:
            k['at'] += SEEK_S; k['left'] -= 1; self.freq = self.wrap(self.freq + k['dir']); self.changed = True
            if k['stop'] and (self.station() or not k['left']): self.tune(self.freq)
        if playing and not self.seek and t >= self.text_at:      # again from time to time: SYNC may not have listened yet
            self.text_at = t + 15; s = self.station()
            self.messages.append(self.message(0x3B, [1, 0, 1] + list((s['text'] if s else '').encode('ascii', 'replace')) + [0]))
        c, self.changed = self.changed, False
        return c

    @staticmethod
    def message(signal, data):
        """What the radio (address 0xB4) says over the transport protocol: TP indication on port 33"""
        body = [signal] + data
        return [0x07, 0, 0, 0, len(body) & 0xff, len(body) >> 8, 0xB4, 0, 0] + body

    def list_message(self, start, count, kind):
        # [4 = answer, status 0, 1 = one byte per character, type, entries here, stations in all, PTY], then per entry
        # [index, frequency (2), flags (2 = traffic programme), PTY, name, 0]
        part = self.stations[start - 1:start - 1 + min(count, 30)]; data = [4, 0, 1, kind & 7, len(part), len(self.stations), 0]
        for i, s in enumerate(part):
            n = (s['freq'] - 76000) // STEP
            data += [start + i, n >> 8, n & 0xff, 2 if s['tp'] else 0, 0] + list(s['name'].strip().encode('ascii', 'replace')) + [0]
        return self.message(0x60, data)

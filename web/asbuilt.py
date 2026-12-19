# SPDX-License-Identifier: GPL-2.0-or-later
"""APIM (7D0) AsBuilt store for synemu3.

config/asbuilt.json keeps the unit's AsBuilt between restarts:
    {"model": "Ford Fiesta 8\"", "saved": "<iso time>", "source": "...",
     "blocks": {"7D0-01-01": "8A6A049A50", ...}}          data bytes only, hex, no checksum
A line's checksum is (0x07 + 0xD0 + block + line + data bytes) & 0xFF (Forscan / UCDS .ab format).
DE block n (DE00..DE08) = AsBuilt block n+1, its lines' data bytes concatenated.
Privacy: no VIN is ever stored or shown. Imports drop <VIN> and VIN-like text in file names; exports carry
the placeholder VIN below. The AsBuilt bytes themselves hold no VIN.
Only the Python standard library is used (portable to Windows).
"""
import datetime, json, os, re, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import features, hostipc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONF = os.path.join(ROOT, 'config')
PATH = os.path.join(CONF, 'asbuilt.json')
MODELS = {'fiesta8': 'Ford Fiesta 8"'}
VIN_PLACEHOLDER = '00000000000000000'

def scrub(name):
    """remove VIN-like runs (17 chars, no I/O/Q) from an import file name"""
    return re.sub(r'(?i)[A-HJ-NPR-Z0-9]{17}', 'VIN', str(name))[:80]

# Data length (bytes) of each APIM line on this firmware: DE sizes from VS_DiagService (DE_BYTES.xml).
LAYOUT = {'7D0-01-01': 5, '7D0-01-02': 5, '7D0-02-01': 5, '7D0-02-02': 5, '7D0-02-03': 2, '7D0-03-01': 5,
          '7D0-04-01': 5, '7D0-04-02': 2, '7D0-05-01': 5, '7D0-05-02': 1, '7D0-06-01': 1, '7D0-07-01': 5,
          '7D0-07-02': 5, '7D0-07-03': 5, '7D0-07-04': 1, '7D0-08-01': 5, '7D0-08-02': 5, '7D0-09-01': 5,
          '7D0-09-02': 5, '7D0-09-03': 5, '7D0-09-04': 5}

def checksum(addr, data):
    _, b, l = addr.split('-')
    return (0x07 + 0xD0 + int(b, 16) + int(l, 16) + sum(data)) & 0xFF

def blank():
    return {'model': MODELS['fiesta8'], 'saved': '', 'source': 'blank',
            'blocks': {a: 'FF' * n for a, n in LAYOUT.items()}}

def load():
    try:
        with open(PATH) as f: cfg = json.load(f)
        cfg.pop('vin', None); return cfg
    except (OSError, ValueError):
        return blank()

def normalize(blocks):
    """validate {addr: hex} -> {addr: HEX}; raises ValueError"""
    out = {}
    for a, h in blocks.items():
        a = a.upper()
        if not re.fullmatch(r'7D0-0[1-9]-0[1-9]', a): raise ValueError('bad address ' + a)
        h = re.sub(r'[\s-]', '', h).upper()
        if not re.fullmatch(r'([0-9A-F]{2})+', h): raise ValueError(f'{a}: not hex')
        if a in LAYOUT and len(h) != 2 * LAYOUT[a]: raise ValueError(f'{a}: expected {LAYOUT[a]} bytes, got {len(h)//2}')
        out[a] = h
    return out

def save(cfg):
    cfg = dict(cfg); cfg.pop('vin', None); cfg['blocks'] = normalize(cfg.get('blocks', {}))
    cfg['saved'] = datetime.datetime.now().isoformat(timespec='seconds')
    os.makedirs(CONF, exist_ok=True)
    tmp = PATH + '.tmp'
    with open(tmp, 'w') as f: json.dump(cfg, f, indent=1, sort_keys=True)
    hostipc.replace(tmp, PATH)                                 # atomic: a crash never leaves half a file
    return cfg

def lines(cfg):
    """[(addr, data bytes, checksum)] in address order"""
    out = []
    for a in sorted(cfg['blocks']):
        d = bytes.fromhex(cfg['blocks'][a]); out.append((a, d, checksum(a, d)))
    return out

def de_bytes(cfg):
    """{'DE00': bytes, ...} as VS_DiagService sees them"""
    de = {}
    for a, d, _ in lines(cfg):
        k = 'DE%02d' % (int(a.split('-')[1]) - 1); de[k] = de.get(k, b'') + d
    b = bytearray(de.get('DE00', b''))                         # navigation: DE00 byte 5, bits 2-1 (OID 53): 1 = enabled
    if len(b) > 5:                                             # follows the feature switch, whatever the AsBuilt says
        if not features.load()['navigation']: b[5] &= ~6
        elif not b[5] & 6: b[5] |= 2
        de['DE00'] = bytes(b)
    return de

def parse_ab(text):
    """Forscan/UCDS .ab XML or plain text lines ('7D0-01-01 8A6A 049A 50BB' / '7D0-01-01: 8A6A049A50BB').
    Returns (blocks, bad checksum lines). The checksum byte is checked and dropped; any <VIN> is ignored."""
    blocks, bad = {}, []
    rows = re.findall(r'<DATA LABEL="(7D0-\d\d-\d\d)">(.*?)</DATA>', text, re.S)
    if rows: rows = [(a, ''.join(re.findall(r'<CODE>([^<]*)</CODE>', b))) for a, b in rows]
    else: rows = re.findall(r'(7D0-\d\d-\d\d)\s*:?\s*([0-9A-Fa-f][0-9A-Fa-f \-]*)', text)
    for a, h in rows:
        h = re.sub(r'[\s-]', '', h).upper()
        if len(h) < 4 or len(h) % 2: continue
        d = bytes.fromhex(h[:-2]); cs = int(h[-2:], 16)
        if checksum(a, d) != cs: bad.append(a)
        blocks[a] = d.hex().upper()
    if not blocks: raise ValueError('no APIM (7D0-xx-xx) lines found')
    return blocks, bad

def to_ab(cfg):
    """export as a Forscan-style .ab file (APIM module only)"""
    rows = []
    for a, d, cs in lines(cfg):
        h = d.hex().upper() + '%02X' % cs
        codes = ''.join(f'<CODE>{h[i:i+4]}</CODE>' for i in range(0, len(h), 4))
        rows.append(f'<DATA LABEL="{a}">{codes}</DATA>')
    return ('<AS_BUILT_DATA><VEHICLE><VIN>%s</VIN><BCE_MODULE>%s</BCE_MODULE></VEHICLE></AS_BUILT_DATA>\n'
            % (VIN_PLACEHOLDER, ''.join(rows)))

# VMCU tables, vmcu_fw.json: each OID's value length and access, the length of each signal the CCPU sends on CAN, and
# the AsBuilt OID map, as decoded from VMCU firmware 1U5T-14G374-DA. Without the file the VMCU stand-in works from
# vmcu_oidmap.json alone (as up to v0.5).
FW_PATH = os.path.join(ROOT, 'vmcu_fw.json')
# AsBuilt OIDs always answered 0, whatever the AsBuilt says, because the emulated car can't do what they describe. Up
# to v0.5 both were 0 anyway (not in vmcu_oidmap.json).
# - 202 (DE07 byte 1 bit 2), with 205 (park assist type): Active Park Assist. With no APA module on CAN, SYNC sends "APA
#   force camera off" and the reverse camera never shows.
# - 127 (DE05 byte 0 bit 4): where VS_CANShadow takes reverse from (VS_CAL_SVC_IF_REVERSE_GEAR). 0 is Legacy, 0x109,
#   which vmcu.py sends; with 1 no gear signal tried (0x202, 0x20A, 0x213, 0x38A, 0x3B2) reached SS_RVC.
NO_MODULE = {(0xA0, 202), (0xA0, 127)}
_FW = {}
def vmcu_fw():
    """{'oid': {(major, minor): (length, access)}, 'tx': {(class, id16): length}, 'asbuilt': {(major, minor): bits}}"""
    if not _FW:
        try: f = json.load(open(FW_PATH))
        except (OSError, ValueError): f = {}
        _FW.update(oid={(a, b): (n, acc) for a, b, n, acc in f.get('oids', [])},
                   tx={(c, i): n for c, i, n in f.get('tx', [])},
                   asbuilt={(x['major'], x['minor']): [tuple(b) for b in x['bits']] for x in f.get('asbuilt', [])})
        _FW['asbuilt'].update({o: [] for o in NO_MODULE})
    return _FW

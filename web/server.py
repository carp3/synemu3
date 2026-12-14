#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""synemu3 web front end: the head unit in a browser.

    python3 web/server.py [--port 8333]     then open http://127.0.0.1:8333/

Serves web/index.html and:
  GET  /frame?after=N   next screen frame (zlib-deflated RGB, top-down) once glhost's frame counter > N;
                        headers X-Seq, X-W, X-H. glhost writes the frames to out/glctl/frame.bin (glhost.sh).
  POST /touch           {"p": "down"|"move"|"up", "x": .., "y": ..}  guest display pixels -> glhost input
  POST /key             {"k": name, "down": 0|1} or {"rot": "vol"|"tune", "n": +-detents}  -> glhost input
  GET  /state           car state; POST /state {"door": "open"|"closed", "ign": "off"|"acc"|"run"|"start"}
Only the Python standard library is used (portable to Windows; there glhost's input socket is replaced by
its glinput.cmd file fallback).
"""
import argparse, json, mmap, os, socket, struct, subprocess, sys, threading, time, zipfile, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asbuilt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import features, hostipc
# (re)start the unit; this server keeps running
START = ([sys.executable, os.path.join(ROOT, 'synemu.py'), 'start'] if hostipc.WINDOWS
         else ['bash', os.path.join(ROOT, 'start.sh')])
from wifi_ap import AccessPoint, load_access_points, save_access_points
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import usbdisk

OUT = os.path.join(ROOT, 'out')
CTL = os.path.join(OUT, 'glctl')
FRAME = os.path.join(CTL, 'frame.bin')
MAGIC = 0x52464449
WIFI_LOCK = threading.Lock()

# Hardware keys of the unit in bezel.webp -> codes queued as glhost input type 1 (key) / 2 (rotary).
# NOTE: nothing in the guest consumes these yet (the real path is the faceplate/VMCU key messages).
ICP_KEYS = {'power': 31, 'sound': 24, 'seek_down': 50, 'play': 102, 'seek_up': 51, 'screen_off': 80}   # ICP button IDs

def glinput(line):
    """send one control line to glhost (datagram socket, file fallback)"""
    path = os.path.join(CTL, 'input.sock')
    if hasattr(socket, 'AF_UNIX') and os.path.exists(path):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.sendto(line.encode(), path); s.close(); return
        except OSError:
            pass
    with open(os.path.join(CTL, 'glinput.cmd'), 'a') as f:
        f.write(line + '\n')

HMP_LOCK = threading.Lock()
def hmp_all(cmd):
    """one QEMU human-monitor command; its output lines (reads until the next (qemu) prompt)"""
    with HMP_LOCK:
        s = hostipc.connect('monitor', 2.0)
        def until_prompt():
            b = b''
            while not b.rstrip().endswith(b'(qemu)'):
                d = s.recv(4096)
                if not d: break
                b += d
            return b.decode(errors='replace')
        try:
            until_prompt(); s.sendall((cmd + '\n').encode()); out = until_prompt()
        finally:
            s.close()
    out = out.replace('\r', '')
    return [l.strip() for l in out.split('\n')[1:] if l.strip() and '\x1b' not in l and not l.startswith('(qemu)')]

def hmp(cmd):
    """one monitor command; its last output line"""
    lines = hmp_all(cmd)
    return lines[-1] if lines else ''

# USB flash drive: a zip becomes a FAT32 image (tools/usbdisk.py) that QEMU plugs into the unit's USB port
# (xHCI on the board, port 1). out/usb/stick.json describes the last image.
USB_DIR = os.path.join(OUT, 'usb')
USB_IMG, USB_INFO = os.path.join(USB_DIR, 'stick.img'), os.path.join(USB_DIR, 'stick.json')
USB_LOCK = threading.Lock()
USB_MAX = 32 << 30

def usb_plugged():
    try: return 'ID: usbstick' in '\n'.join(hmp_all('info usb'))
    except OSError: return None                   # unit not running

def usb_state():
    try: info = json.load(open(USB_INFO))
    except (OSError, ValueError): info = None
    if info and not os.path.exists(USB_IMG): info = None
    return {'image': info, 'plugged': usb_plugged()}

def usb_error(e):
    if isinstance(e, (ConnectionError, FileNotFoundError, TimeoutError)): return f'The unit is not running ({e}).'
    return f'The USB stick could not be changed: {e}'

def usb_eject():
    if usb_plugged():
        hmp('device_del usbstick')
        for _ in range(50):                       # the guest acknowledges the removal; the drive goes with it
            if not usb_plugged() and 'usbstick' not in '\n'.join(hmp_all('info block')): break
            time.sleep(0.1)

def usb_insert():
    usb_eject()
    # QEMU option syntax: a comma in a value is doubled. Monitor syntax: an argument with spaces (the folder may have
    # some) must be a quoted string, with backslashes and quotes escaped.
    path = USB_IMG.replace(',', ',,').replace('\\', '\\\\').replace('"', '\\"')
    out = '\n'.join(hmp_all(f'drive_add 0 "if=none,id=usbstick,format=raw,file={path}"'))
    if out != 'OK': raise OSError(out or 'drive_add failed')
    out = hmp('device_add usb-storage,drive=usbstick,id=usbstick,removable=on,port=1')
    if out: hmp('drive_del usbstick'); raise OSError(out)

def usb_upload(handler, name):
    """Store the uploaded zip, build the image and plug it in."""
    n = int(handler.headers.get('Content-Length') or 0)
    if not 0 < n <= USB_MAX: raise ValueError('Choose a zip file (up to 32 GB).')
    os.makedirs(USB_DIR, exist_ok=True)
    tmp = os.path.join(USB_DIR, 'upload.zip')
    try:
        with open(tmp, 'wb') as f:
            while n:
                d = handler.rfile.read(min(n, 1 << 20))
                if not d: raise ValueError('Upload interrupted.')
                f.write(d); n -= len(d)
        with USB_LOCK:
            usb_eject()                           # the image is replaced: never under a plugged stick
            try: st = usbdisk.build(tmp, USB_IMG, os.path.splitext(name)[0][:11] or 'SYNCUSB')
            except (zipfile.BadZipFile, OSError) as e: raise ValueError(f'Not a usable zip file ({e}).')
            st['name'] = name
            with open(USB_INFO, 'w') as f: json.dump(st, f)
            usb_insert()
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

WAKING = [0.0]                  # time of the last wake request (cold boot in progress)
def read(name):
    try: return open(os.path.join(OUT, name)).read().strip()
    except OSError: return None
def get_state():
    st = {'door': None, 'ign': read('vmcu_ign.cur'), 'vm': True, 'power': read('vmcu_power') or 'on'}
    try: st['door'] = 'open' if hmp('qom-get /machine door-open') == 'true' else 'closed'
    except OSError: st['vm'] = False
    st['setup'] = read('setup_status') or ''                 # a new unit being set up (firstboot.py)
    if not st['vm']:
        st['power'] = 'booting' if time.time() - WAKING[0] < 20 else 'off'
        st['door'] = LAST_DOOR[0]
    return st
LAST_DOOR = ['closed']

def wake(ign):
    """unlock / ignition while the unit is off: the VMCU powers the CCPU -> cold boot (start.sh restarts QEMU,
    glhost and vmcu.py; this server keeps running)"""
    if time.time() - WAKING[0] < 20: return
    WAKING[0] = time.time()
    with open(os.path.join(OUT, 'vmcu_power'), 'w') as f: f.write('booting')
    with open(os.path.join(OUT, 'logs', 'wake.log'), 'ab') as log:
        subprocess.Popen(START + ['--ign', ign], cwd=ROOT, stdout=log, stderr=log,
                         start_new_session=True)

def set_state(req):
    power = get_state()['power']
    off = power in ('off', 'booting')
    act = req.get('power')                                   # power buttons: shutdown | wakeup | suspend | resume
    if req.get('battery') == 'off':                          # battery disconnect: hard power cut, no shutdown
        with open(os.path.join(OUT, 'vmcu_power'), 'w') as f: f.write('off')
        try: hmp('quit')
        except OSError: pass
        return
    if off:                                                  # SYNC unpowered: Wakeup/Resume or ignition on = cold boot
        if act in ('wakeup', 'resume') or req.get('ign') in ('acc', 'run', 'start'):
            wake(req.get('ign') if req.get('ign') in ('acc', 'run', 'start') else read('vmcu_ign.cur') or 'off')
        return
    if act in ('shutdown', 'suspend', 'resume', 'wakeup'):   # handled by the VMCU stand-in (vmcu.py)
        with open(os.path.join(OUT, 'vmcu_cmd'), 'w') as f: f.write('resume' if act == 'wakeup' else act)
        time.sleep(0.3); return
    if req.get('door') in ('open', 'closed'):
        LAST_DOOR[0] = req['door']
        hmp('qom-set /machine door-open ' + ('on' if req['door'] == 'open' else 'off'))   # GPIO6.30 (animation player)
        with open(os.path.join(OUT, 'vmcu_door'), 'w') as f: f.write(req['door'])          # 0x3B3 DrStatDrv (power manager)
    if req.get('ign') in ('off', 'acc', 'run', 'start'):
        with open(os.path.join(OUT, 'vmcu_ign'), 'w') as f: f.write(req['ign'])
        for _ in range(20):                                  # vmcu.py picks it up within ~0.1 s
            if not os.path.exists(os.path.join(OUT, 'vmcu_ign')): break
            time.sleep(0.05)

ASB_DIRTY = [False]                                     # saved since the unit last booted -> restart needed
# Instrument cluster ("IPC"): SYNC sends LBP packets to the cluster over CAN display TP (VMCU port 33). There is no
# cluster here, so vmcu.py logs them to out/cluster.jsonl. TP_SEND payload: seq16, len16, TA (0xD0), code, flags, data.
# code = the first argument VS_ClusterProxyServer passes to VS_CANShadow_SendTp_Req (grouped by its callers).
CLUSTER_CODES = {
    0xC0: 'Navigation guidance', 0x41: 'Navigation', 0x42: 'Media', 0x56: 'Media', 0x43: 'Phone caller ID',
    0xB6: 'Phone / projection', 0xB7: 'Menu / list reply', 0xAC: 'Hazard event', 0xA8: 'Unit info', 0xCB: 'Status',
    0xCC: 'Status',
}
def _texts(b):
    """printable ASCII runs and Latin UTF-16LE runs (>= 3 chars, with a letter or digit)"""
    ok = lambda w: len(w) >= 3 and any(ch.isalnum() for ch in w)
    out, cur = [], ''
    for c in list(b) + [0]:
        if 32 <= c < 127: cur += chr(c); continue
        if ok(cur.strip()): out.append(cur.strip())
        cur = ''
    for k in (0, 1):
        cur = ''
        for i in range(k, len(b) - 1, 2):
            ch = chr(b[i] | b[i + 1] << 8)
            if 0x20 <= ord(ch) < 0x250 and ch.isprintable(): cur += ch; continue
            if ok(cur.strip()) and cur.strip() not in out: out.append(cur.strip())
            cur = ''
        if ok(cur.strip()) and cur.strip() not in out: out.append(cur.strip())
    return out
CL_LOCK = threading.Lock()
CL = {'off': 0, 'ino': None, 'latest': {}, 'recent': [], 'open': False}
def _locked(lk, fn):
    with lk: return fn()

def wifi_access_points(change=None):
    with WIFI_LOCK:
        points = {point.ssid: point for point in load_access_points()}
        if change is not None:
            if not isinstance(change, dict) or not isinstance(change.get('ssid'), str):
                raise ValueError('Enter an SSID.')
            if change.get('action') == 'save':
                point = AccessPoint.create(change['ssid'], change.get('password', ''))
                points[point.ssid] = point
            elif change.get('action') == 'remove':
                points.pop(change['ssid'], None)
            else:
                raise ValueError('Choose an access point action.')
            save_access_points(list(points.values()))
        return [{'ssid': point.ssid, 'security': 'WPA2' if point.pmk else 'Open'}
                for point in points.values()]

def cluster_state():
    """Reads out/cluster.jsonl incrementally. A street name is sent once, at route start, while keep-alives
    repeat every few seconds, so state is kept per (code, sub-type = first data byte), not per code, and is
    not limited to a tail of the file. An empty text for a sub-type clears it."""
    path = os.path.join(OUT, 'cluster.jsonl')
    try: st = os.stat(path)
    except OSError: st = None
    if st is None or st.st_ino != CL['ino'] or st.st_size < CL['off']:     # new boot: vmcu.py recreated it
        CL.update(off=0, ino=st and st.st_ino, latest={}, recent=[], open=False)
    if st is not None and st.st_size > CL['off']:
        with open(path, 'rb') as f:
            f.seek(CL['off']); chunk = f.read(st.st_size - CL['off'])
        end = chunk.rfind(b'\n') + 1; CL['off'] += end
        for line in chunk[:end].decode('latin1').splitlines():
            try: r = json.loads(line)
            except ValueError: continue
            if r.get('id') == 1: CL['open'] = True
            if r.get('id') != 5: continue
            b = bytes.fromhex(r['data'])
            if len(b) < 8: continue
            code = b[5]; data = b[7:]
            e = {'t': r['t'], 'code': '%02X' % code, 'sub': '%02X' % data[0],
                 'label': CLUSTER_CODES.get(code, 'LBP %02X' % code), 'hex': data.hex(' '), 'text': _texts(data)}
            CL['latest'][(code, data[0])] = e; CL['recent'].append(e)
        del CL['recent'][:-15]
    return {'open': CL['open'] or bool(CL['latest']), 'latest': sorted(CL['latest'].values(), key=lambda e: -e['t']),
            'recent': CL['recent'][::-1]}

def gps_get():
    try:
        with open(os.path.join(CTL, 'gps.json')) as f: return json.load(f)
    except (OSError, ValueError): return {'lat': None, 'lon': None}

def asbuilt_state():
    cfg = asbuilt.load()
    return {'model': cfg.get('model'), 'saved': cfg.get('saved', ''), 'source': cfg.get('source', ''),
            'blocks': cfg['blocks'], 'checksums': {a: '%02X' % c for a, _, c in asbuilt.lines(cfg)},
            'layout': asbuilt.LAYOUT, 'models': asbuilt.MODELS, 'restart_needed': ASB_DIRTY[0], 'applying': APPLYING[0]}

def features_state():
    run = features.running() if get_state()['vm'] else features.load()
    return {'set': features.load(), 'running': run, 'maps': features.has_maps(), 'windows': hostipc.WINDOWS,
            'restart_needed': run != features.load(), 'applying': APPLYING[0]}

def boot_unit():
    with open(os.path.join(OUT, 'vmcu_power'), 'w') as f: f.write('booting')
    with open(os.path.join(OUT, 'logs', 'wake.log'), 'ab') as log:
        subprocess.run(START + ['--ign', read('vmcu_ign.cur') or 'run'], cwd=ROOT, stdout=log, stderr=log, start_new_session=True)

def restart_once():
    """apply changed features: one restart (they are read when the unit starts)"""
    if APPLYING[0]: return
    APPLYING[0] = 'restarting'; WAKING[0] = time.time()
    def run():
        try: boot_unit()
        finally: APPLYING[0] = ''
    threading.Thread(target=run, daemon=True).start()

def restart():
    """apply a saved AsBuilt: full restart (QEMU, glhost, vmcu.py) so the firmware re-reads it from the VMCU.
    Two passes: on the first boot the unit learns the new config about 45 s in (VS_DiagService OID request) and stores
    it (DPS, persistent out/state.qcow2); a running HMI that gets its config changed under it can crash
    (ViewManager::widgetLoaded race), so once it is stored we restart again and the HMI starts with it."""
    ASB_DIRTY[0] = False; WAKING[0] = time.time()
    def run():
        APPLYING[0] = 'restarting (1/2)'; boot_unit(); t = time.time()
        while time.time() - t < 240:                     # wait for the AsBuilt OID request, then for DPS to be written
            try:
                if any('DATA port 38 msg 0x02' in l and len(l) > 400 for l in open(os.path.join(OUT, 'logs', 'vmcu.log'), errors='replace')):
                    APPLYING[0] = 'storing AsBuilt'; time.sleep(60); break
            except OSError: pass
            time.sleep(2)
        APPLYING[0] = 'restarting (2/2)'; boot_unit(); APPLYING[0] = ''
    threading.Thread(target=run, daemon=True).start()

APPLYING = ['']

class Frames:
    """reads glhost's shared frame file: u32 magic, seq, w, h, writing; RGB rows from offset 32"""
    def __init__(self): self.mm = None; self.ino = None; self.checked = 0; self.cache = (0, b'', 0, 0)
    def _map(self):
        now = time.time()
        if now - self.checked >= 1.0:              # glhost recreates the file on every restart: follow the new one
            self.checked = now
            try: ino = os.stat(FRAME).st_ino
            except OSError: ino = None
            if ino != self.ino:
                if self.mm is not None: self.mm.close()
                self.mm = None; self.ino = None; self.cache = (0, b'', 0, 0)
                if ino is not None:
                    try:
                        with open(FRAME, 'rb') as f: self.mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
                        self.ino = ino
                    except (OSError, ValueError): self.mm = None
        return self.mm
    def get(self, after, timeout=1.0):
        end = time.time() + timeout
        while True:
            mm = self._map()
            if mm:
                magic, seq, w, h, writing = struct.unpack_from('<5I', mm, 0)
                if magic == MAGIC and seq != after and writing != seq + 1 and w and h:
                    if self.cache[0] == seq: return self.cache
                    data = mm[32:32 + w * h * 3]
                    if struct.unpack_from('<I', mm, 4)[0] == seq:          # not torn by a newer write
                        self.cache = (seq, zlib.compress(data, 1), w, h); return self.cache
            if time.time() >= end: return None
            time.sleep(0.003)
FRAMES = Frames(); FLOCK = threading.Lock()

# Console panel: GET /log?src=events|vmcu|guest|serial&after=OFFSET -> {"off": new offset, "lines": [...]}
# (first call with after=-1 returns the tail). Offsets are byte positions; a log restarted by start.sh shrinks,
# which resets the reader.
LOGS = {'events': 'vmcu.log', 'vmcu': 'vmcu.log', 'guest': 'glhost.log', 'serial': 'console.log'}
EVENTS = ('power ->', 'car ', 'ignition', 'DATA port 8 ', 'teardown', 'connected', 'monitor:')
def read_log(src, after, maxbytes=64 << 10):
    path = os.path.join(OUT, 'logs', LOGS.get(src, 'vmcu.log'))
    try: size = os.path.getsize(path)
    except OSError: return {'off': 0, 'lines': []}
    if after < 0 or after > size: after = max(0, size - (256 << 10 if src == 'events' else maxbytes))
    with open(path, 'rb') as f:
        f.seek(after); data = f.read(min(size - after, 1 << 20))
    cut = data.rfind(b'\n') + 1                  # only whole lines
    lines = data[:cut].decode('utf-8', 'replace').splitlines()
    if after and lines and src != 'events' and after == max(0, size - maxbytes): lines = lines[1:]
    if src == 'events': lines = [l for l in lines if any(k in l for k in EVENTS)]
    elif src == 'guest': lines = [l for l in lines if not l.endswith(('e1 ffffffff 0', 'e2 ffffffff 0', 'e0 0 0'))]
    return {'off': after + cut, 'lines': lines[-500:]}

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'synemu3-web'                   # web.sh looks for it to reuse a running server
    def log_message(self, *a): pass
    def send(self, code, body, ctype='application/json', extra=None):
        self.send_response(code); self.send_header('Content-Type', ctype); self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra or {}).items(): self.send_header(k, str(v))
        self.end_headers()
        if self.command != 'HEAD': self.wfile.write(body)
    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}')
    def do_HEAD(self):                                # asked first by some browser launchers (GNOME's gio open)
        self.do_GET()
    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ('/', '/index.html'):
            return self.send(200, open(os.path.join(HERE, 'index.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/bezel.webp':
            return self.send(200, open(os.path.join(HERE, 'bezel.webp'), 'rb').read(), 'image/webp')
        if u.path == '/frame':
            after = int(parse_qs(u.query).get('after', ['0'])[0])
            with FLOCK: fr = FRAMES.get(after)
            if not fr: return self.send(204, b'')
            seq, data, w, h = fr
            return self.send(200, data, 'application/octet-stream', {'X-Seq': seq, 'X-W': w, 'X-H': h})
        if u.path == '/state':
            return self.send(200, json.dumps(get_state()).encode())
        if u.path in ('/features', '/features.html'):
            return self.send(200, open(os.path.join(HERE, 'features.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/features':
            return self.send(200, json.dumps(features_state()).encode())
        if u.path in ('/asbuilt', '/asbuilt.html'):
            return self.send(200, open(os.path.join(HERE, 'asbuilt.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/can', '/can.html'):
            return self.send(200, open(os.path.join(HERE, 'can.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/wifi', '/wifi.html'):
            return self.send(200, open(os.path.join(HERE, 'wifi.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/wifi':
            try: return self.send(200, json.dumps(wifi_access_points()).encode())
            except (OSError, ValueError, TypeError, KeyError):
                return self.send(500, b'{"error":"Unable to read the access point settings."}')
        if u.path == '/api/gps':                          # custom GPS position (out/glctl/gps.json)
            return self.send(200, json.dumps(gps_get()).encode())
        if u.path == '/api/cluster':                      # what SYNC sends to the (missing) instrument cluster
            return self.send(200, json.dumps(_locked(CL_LOCK, cluster_state)).encode())
        if u.path == '/api/can':                          # vmcu.py writes out/can_state.json every 0.5 s
            try: return self.send(200, open(os.path.join(OUT, 'can_state.json'), 'rb').read())
            except OSError: return self.send(200, b'{"rx":{},"tx":{},"trace":[],"link":false}')
        if u.path.startswith('/media/'):                  # demo radio tracks (media/, user-supplied, see README)
            name = os.path.basename(u.path); fp = os.path.join(ROOT, 'media', name)
            ext = os.path.splitext(name)[1].lower(); types = {'.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.m4a': 'audio/mp4', '.wav': 'audio/wav'}
            if ext not in types or not os.path.isfile(fp): return self.send(404, b'')
            return self.send(200, open(fp, 'rb').read(), types[ext])
        if u.path == '/api/media':                        # which demo tracks exist
            d = os.path.join(ROOT, 'media')
            return self.send(200, json.dumps(sorted(f for f in (os.listdir(d) if os.path.isdir(d) else []) if f.lower().endswith(('.mp3', '.ogg', '.m4a', '.wav')))).encode())
        if u.path == '/api/asbuilt':
            return self.send(200, json.dumps(asbuilt_state()).encode())
        if u.path == '/api/usb':
            return self.send(200, json.dumps(usb_state()).encode())
        if u.path == '/api/asbuilt/export':
            cfg = asbuilt.load(); name = 'synemu3_APIM.ab'
            return self.send(200, asbuilt.to_ab(cfg).encode(), 'application/xml',
                             {'Content-Disposition': f'attachment; filename="{name}"'})
        if u.path == '/log':
            q = parse_qs(u.query)
            return self.send(200, json.dumps(read_log(q.get('src', ['events'])[0], int(q.get('after', ['-1'])[0]))).encode())
        self.send(404, b'{}')
    def do_POST(self):
        u = urlparse(self.path)
        if u.path == '/api/usb/upload':                   # body: the zip file itself (?name=...)
            name = os.path.basename(parse_qs(u.query).get('name', ['stick.zip'])[0]) or 'stick.zip'
            try: usb_upload(self, name)
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(503, json.dumps({'error': usb_error(e)}).encode())
            return self.send(200, json.dumps(usb_state()).encode())
        try: req = self.body()
        except ValueError: return self.send(400, b'{}')
        if u.path == '/api/features':                     # {"sound": bool, "wifi": bool}; read at the next start
            ch = {k: req[k] for k in ('sound', 'wifi') if isinstance(req, dict) and isinstance(req.get(k), bool)}
            if not ch: return self.send(400, b'{"error":"Nothing to change."}')
            try: features.save(**ch)
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(features_state()).encode())
        if u.path == '/api/features/apply':
            restart_once(); return self.send(200, json.dumps(features_state()).encode())
        if u.path == '/api/wifi' and not features_state()['running']['wifi']:
            return self.send(409, b'{"error":"Wi-Fi is switched off. Turn it on in Features."}')
        if u.path == '/api/wifi':
            if not isinstance(req, dict):
                return self.send(400, b'{"error":"Enter an SSID."}')
            try: return self.send(200, json.dumps(wifi_access_points(req)).encode())
            except ValueError as exc:
                return self.send(400, json.dumps({'error': str(exc)}).encode())
            except (OSError, TypeError, KeyError):
                return self.send(500, b'{"error":"Unable to save the access point settings."}')
        if u.path == '/touch':
            ph = {'down': 110, 'move': 111, 'up': 112}.get(req.get('p'))
            if ph: glinput('%d %d %d' % (ph, int(req['x']), int(req['y'])))
            return self.send(200, b'{}')
        if u.path == '/key':
            # the Fiesta faceplate is a LIN node (ICP, frame 0x002): vmcu.py builds the frame (see ICP there)
            line = None
            if req.get('k') in ICP_KEYS: line = 'icp %d %s' % (ICP_KEYS[req['k']], 'down' if req.get('down') else 'up')
            elif req.get('rot') in ('vol', 'tune') and int(req.get('n', 0)):
                line = 'knob %s %d' % (req['rot'], max(-7, min(8, int(req['n']))))
            if line:
                with open(os.path.join(OUT, 'vmcu_set'), 'a') as f: f.write(line + '\n')
            return self.send(200, b'{}')
        if u.path == '/api/asbuilt':                      # save edited blocks (data bytes; checksums are computed)
            try:
                cfg = asbuilt.load(); cfg['blocks'].update(asbuilt.normalize(req.get('blocks', {})))
                if req.get('model') in asbuilt.MODELS: cfg['model'] = asbuilt.MODELS[req['model']]
                asbuilt.save(cfg); ASB_DIRTY[0] = True
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(asbuilt_state()).encode())
        if u.path == '/api/asbuilt/import':               # .ab file text (Forscan / UCDS) or 7D0 lines
            try:
                blocks, bad = asbuilt.parse_ab(req.get('text', ''))
                cfg = asbuilt.load(); cfg['blocks'].update(asbuilt.normalize({a: h for a, h in blocks.items() if a in asbuilt.LAYOUT}))
                cfg['source'] = asbuilt.scrub(req.get('name', 'import')); asbuilt.save(cfg); ASB_DIRTY[0] = True
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            st = asbuilt_state(); st['bad_checksums'] = bad
            return self.send(200, json.dumps(st).encode())
        if u.path == '/api/car':                          # car / CAN controls -> out/vmcu_set ("key value" lines)
            lines = []
            if req.get('gear') in ('P', 'R', 'N', 'D'): lines.append('gear ' + req['gear'])
            if 'speed' in req: lines.append('speed %g' % float(req['speed']))
            if 'clock' in req: lines.append('clock ' + ('host' if req['clock'] == 'host' else '%d' % int(req['clock'])))
            if 'can' in req:
                cid = int(str(req['can'].get('id', '')), 16) & 0x7ff; hx = str(req['can'].get('data') or '-')
                if hx != '-' and not all(c in '0123456789abcdefABCDEF ' for c in hx): return self.send(400, b'{}')
                lines.append('can %03X %s' % (cid, hx))
            if lines:
                with open(os.path.join(OUT, 'vmcu_set'), 'a') as f: f.write('\n'.join(lines) + '\n')
            if req.get('ign') in ('off', 'acc', 'run', 'start') or req.get('door') in ('open', 'closed'):
                set_state({k: req[k] for k in ('ign', 'door') if k in req})
            return self.send(200, b'{}')
        if u.path == '/api/gps':
            try:
                lat, lon = float(req['lat']), float(req['lon'])
                if not (-90 <= lat <= 90 and -180 <= lon <= 180): raise ValueError
            except (KeyError, TypeError, ValueError): return self.send(400, b'{"error":"lat/lon"}')
            g = {'lat': round(lat, 7), 'lon': round(lon, 7)}
            os.makedirs(CTL, exist_ok=True); tmp = os.path.join(CTL, 'gps.json.tmp')
            with open(tmp, 'w') as f: f.write(json.dumps(g))
            hostipc.replace(tmp, os.path.join(CTL, 'gps.json'))   # glhost answers the guest's GPS queries from it
            return self.send(200, json.dumps(g).encode())
        if u.path == '/api/usb':                          # {"action": "insert" | "eject"} for the last image
            try:
                with USB_LOCK:
                    if req.get('action') == 'eject': usb_eject()
                    elif req.get('action') == 'insert' and os.path.exists(USB_IMG): usb_insert()
                    else: return self.send(400, b'{"error":"Upload a zip file first."}')
            except OSError as e: return self.send(503, json.dumps({'error': usb_error(e)}).encode())
            return self.send(200, json.dumps(usb_state()).encode())
        if u.path == '/api/restart':                      # apply: full restart of the unit (AsBuilt is read at boot)
            restart(); return self.send(200, json.dumps({'ok': True}).encode())
        if u.path == '/state':
            try: set_state(req)
            except OSError as e: return self.send(503, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(get_state()).encode())
        self.send(404, b'{}')

class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # the browser closed or reloaded the page while an answer (often a screen frame) was on its way: not an error
        if isinstance(sys.exc_info()[1], ConnectionError): return
        super().handle_error(request, client_address)

if __name__ == '__main__':
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=8333); a = ap.parse_args()
    try: srv = Server(('127.0.0.1', a.port), H)
    except OSError as e: sys.exit(f'web UI: cannot use port {a.port} ({e.strerror}); try another one with --port')
    print(f'synemu3 web UI on http://127.0.0.1:{a.port}/', flush=True)
    srv.serve_forever()

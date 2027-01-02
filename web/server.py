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
import argparse, base64, json, mmap, os, posixpath, re, shutil, socket, struct, subprocess, sys, threading, time, zipfile, zlib
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asbuilt, chips
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import climate, features, hostipc, hostload, ports, radio
# (re)start the unit; this server keeps running
START = ([sys.executable, os.path.join(ROOT, 'synemu.py'), 'start'] if hostipc.WINDOWS
         else ['bash', os.path.join(ROOT, 'start.sh')])
from wifi_ap import AccessPoint, load_access_points, save_access_points
sys.path.insert(0, os.path.join(ROOT, 'tools'))
import usbdisk, fmods, disk, qfiles, phone_driver, snapshots

OUT = os.path.join(ROOT, 'out')
CTL = os.path.join(OUT, 'glctl')
FRAME = os.path.join(CTL, 'frame.bin')
MAGIC = 0x52464449
WIFI_LOCK = threading.Lock()

# Hardware keys of the unit in bezel.webp -> codes queued as glhost input type 1 (key) / 2 (rotary).
# NOTE: nothing in the guest consumes these yet (the real path is the faceplate/VMCU key messages).
ICP_KEYS = {'power': 31, 'sound': 24, 'seek_down': 50, 'play': 102, 'seek_up': 51, 'screen_off': 80}   # ICP button IDs

GLINPUT_LOCK = threading.Lock()
def glinput(line):
    """send one control line to glhost (datagram socket, file fallback)"""
    path = os.path.join(CTL, 'input.sock')
    if hasattr(socket, 'AF_UNIX') and os.path.exists(path):
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM); s.sendto(line.encode(), path); s.close(); return
        except OSError:
            pass
    with GLINPUT_LOCK:                                    # one line at a time, in order
        for i in range(50):
            try:
                with open(os.path.join(CTL, 'glinput.cmd'), 'a') as f: f.write(line + '\n')
                return
            except PermissionError:                       # Windows: glhost is just taking the file
                if i == 49: raise
                time.sleep(.002)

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
    return {'image': info, 'plugged': usb_plugged(), 'pad': pad_plugged(), 'pad_on': PAD['want'], 'pad_ok': pad_ok()}

def usb_error(e):
    if isinstance(e, (ConnectionError, FileNotFoundError, TimeoutError)): return f'The unit is not running ({e}).'
    return f'The USB stick could not be changed: {e}'

def usb_eject(pad=True):
    if usb_plugged():
        hmp('device_del usbstick')
        for _ in range(50):                       # the guest acknowledges the removal; the drive goes with it
            if not usb_plugged() and 'usbstick' not in '\n'.join(hmp_all('info block')): break
            time.sleep(0.1)
    if pad and PAD['want']:
        try: pad_plug()                           # the port is free again, and the keyboard drives the pad
        except OSError: pass

def usb_insert():
    usb_eject(pad=False)
    phone_disconnect()
    pad_unplug()                                  # one USB port: the gamepad steps aside
    # QEMU option syntax: a comma in a value is doubled. Monitor syntax: an argument with spaces (the folder may have
    # some) must be a quoted string, with backslashes and quotes escaped.
    path = USB_IMG.replace(',', ',,').replace('\\', '\\\\').replace('"', '\\"')
    out = '\n'.join(hmp_all(f'drive_add 0 "if=none,id=usbstick,format=raw,file={path}"'))
    if out != 'OK': raise OSError(out or 'drive_add failed')
    out = hmp('device_add usb-storage,drive=usbstick,id=usbstick,removable=on,port=1')
    if out: hmp('drive_del usbstick'); raise OSError(out)

# ---- Gamepad: a USB pad (synemu-pad in the QEMU patch, a "Logitech Dual Action") whose state the Unit page sets
# from the keyboard. It is plugged only while the page's "Keyboard -> gamepad" is on (SYNC itself shows "This USB device
# is not supported" for it), and the board has one USB port: never while the stick is in.
PAD = {'sock': None, 'lock': threading.Lock(), 'want': False}
def pad_ok():
    try: return open(os.path.join(OUT, 'pad_ok')).read().strip() == '1'
    except OSError: return None                   # written by run.py at start
def pad_plugged():
    try: return 'ID: pad' in '\n'.join(hmp_all('info usb'))
    except OSError: return None
def pad_plug():
    if pad_plugged() is False and usb_plugged() is False and not phone_plugged():
        hmp('device_add synemu-pad,chardev=pad,id=pad,port=1')
def pad_unplug():
    if pad_plugged():
        hmp('device_del pad')
        for _ in range(50):
            if not pad_plugged(): break
            time.sleep(0.1)
def pad_send(st):
    """st: x, y, z, rz (0..255, 128 at rest), hat (0..7 clockwise from up, 8 = none), buttons (bit 0 = button 1)"""
    ax = [max(0, min(255, int(st.get(k, 128)))) for k in ('x', 'y', 'z', 'rz')]
    hat, b = int(st.get('hat', 8)) & 15, int(st.get('buttons', 0)) & 0xfff
    frame = bytes([0xa5] + ax + [hat | (b & 15) << 4, b >> 4 & 0xff, 0])
    with PAD['lock']:
        for attempt in (0, 1):
            try:
                if PAD['sock'] is None: PAD['sock'] = hostipc.connect('pad', 2.0)
                PAD['sock'].sendall(frame); return
            except OSError:
                try: PAD['sock'] and PAD['sock'].close()
                except OSError: pass
                PAD['sock'] = None
                if attempt: raise

# ---- Phone on the host's USB (Android Auto): QEMU's usb-host (libusb, qemu/build.sh) passes the device at one physical
# port of the host to the unit's USB port. Matched by bus and port, not by ID: SYNC's usblauncher sends every device
# the Android accessory request (AOA table in rules_otg.lua), the phone drops off and comes back as 18d1:2d00..2d05 on
# the same port, and MM_GalService takes it from there. Shares the one port with the stick and the gamepad.
PHONE_VID = {0x18d1: 'Google', 0x04e8: 'Samsung', 0x22b8: 'Motorola', 0x2717: 'Xiaomi', 0x12d1: 'Huawei',
             0x2a70: 'OnePlus', 0x0fce: 'Sony', 0x1004: 'LG', 0x0bb4: 'HTC', 0x05c6: 'Qualcomm', 0x2a45: 'Meizu',
             0x22d9: 'Oppo', 0x2d95: 'Vivo', 0x1ebf: 'Fairphone', 0x0e8d: 'MediaTek', 0x19d2: 'ZTE', 0x17ef: 'Lenovo',
             0x2ae5: 'Fairphone', 0x1bbb: 'Alcatel', 0x0489: 'Foxconn', 0x29a9: 'Nothing'}
def phone_list():
    """host USB devices from QEMU's 'info usbhost': [{bus, port, vid, pid, name, speed, android}]"""
    devs, cur = [], None
    for l in hmp_all('info usbhost'):
        m = re.match(r'Bus (\d+), Addr (\d+), Port ([\d.]+), Speed ([\d.]+)', l)
        if m: cur = {'bus': int(m[1]), 'port': m[3], 'speed': m[4]}; devs.append(cur); continue
        m = re.match(r'Class ([0-9a-f]+): USB device ([0-9a-f]{4}):([0-9a-f]{4}),?\s*(.*)', l)
        if m and cur is not None:
            vid, pid = int(m[2], 16), int(m[3], 16)
            cur.update(vid='%04x' % vid, pid='%04x' % pid, name=m[4].strip() or PHONE_VID.get(vid, 'USB device'),
                       android=vid in PHONE_VID and m[1] in ('00', 'ef', 'ff') or vid == 0x18d1 and 0x2d00 <= pid <= 0x2d05)
    return [d for d in devs if 'vid' in d and d['vid'] != '05ac']     # Apple: SYNC never asks it for Android Auto
def phone_where():
    """'bus-port' of the passed-through phone, '' if none, None if the unit is not running"""
    try: lines = hmp_all('info qtree')
    except OSError: return None
    for i, l in enumerate(lines):
        if 'id "phone"' in l:
            kv = dict(re.findall(r'(hostbus|hostport) = "?([\w.]+)', '\n'.join(lines[i + 1:i + 4])))
            return f"{kv.get('hostbus', '?')}-{kv.get('hostport', '?')}"
    return ''
def phone_plugged():
    w = phone_where()
    return None if w is None else bool(w)
def usbdk():
    """UsbDk is installed (Windows): QEMU then uses it instead of WinUSB, and with a phone plugged in the device list hangs"""
    return os.name == 'nt' and os.path.exists(os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'System32', 'UsbDkHelper.dll'))
def phone_state(devices=False):
    # devices: the host's USB devices (info usbhost). Only on request: libusb enumerates them, and on Windows that
    # disturbed a phone in use (it chimed as if plugged in again) when the page asked every few seconds.
    w = phone_where()
    st = {'plugged': None if w is None else bool(w), 'at': w or None, 'usbhost': PHONE_OK(), 'windows': os.name == 'nt',
          'usbdk': usbdk()}
    # QEMU keeps a usb-host device that it cannot open (a phone in use elsewhere, the moment the
    # phone re-enumerates) and attaches it once it can; only then does 'info usb' list it
    if w:
        # an unopened one is listed too, as 'Product USB Host Device' at 1.5 Mb/s
        try: st['attached'] = any('ID: phone' in l and 'Product USB Host Device' not in l for l in hmp_all('info usb'))
        except OSError: st['attached'] = None
    if devices:
        try: st['devices'] = phone_list() if st['usbhost'] and not st['usbdk'] else []
        except OSError: st['devices'] = []
    return st
def PHONE_OK():
    try: return open(os.path.join(OUT, 'usbhost_ok')).read().strip() == '1'
    except OSError: return None                   # written by run.py at start
def phone_connect(bus, port):
    if not PHONE_OK(): raise OSError('not available here')
    if usbdk(): raise OSError('Uninstall "UsbDk Runtime Libraries" in Windows first, then restart the unit.')
    d = None
    if os.name == 'nt':
        d = next((d for d in phone_list() if (d['bus'], d['port']) == (int(bus), port)), None)
        if d is None: raise OSError('The phone is gone. Press \u21bb and try again.')
        if not d['android']: raise OSError('This does not look like an Android phone.')      # its Windows driver is replaced
        # WinUSB cannot reset the phone, so one that is in accessory mode keeps its old session and SYNC drops it at once.
        # Refused before anything is disconnected: Android Auto may be running.
        if d['vid'] == '18d1' and '2d00' <= d['pid'] <= '2d05':
            raise OSError('The phone is still in Android Auto mode. To start again, unplug it, plug it in, press \u21bb and Connect.')
    phone_disconnect(); usb_eject(pad=False); pad_unplug()
    # Windows' drivers keep QEMU away from the phone (tools/phone_driver.py). Lend it before QEMU has the device: a phone
    # hung when Windows changed its driver while QEMU tried to open it.
    if d: phone_driver.borrow(int(d['vid'], 16), int(d['pid'], 16))
    out = hmp(f'device_add usb-host,hostbus={int(bus)},hostport={port},id=phone,port=1')
    # On macOS libusb has no kernel-driver query: QEMU prints "libusb_kernel_driver_active: -5" and goes on.
    if not phone_plugged(): raise OSError(out or 'device_add failed')
def phone_disconnect():
    if phone_plugged():
        hmp('device_del phone')
        for _ in range(50):
            if not phone_plugged(): break
            time.sleep(0.1)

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
            usb_eject(pad=False)                         # the image is replaced: never under a plugged stick
            try: st = usbdisk.build(tmp, USB_IMG, os.path.splitext(name)[0][:11] or 'SYNCUSB')
            except (zipfile.BadZipFile, OSError) as e: raise ValueError(f'Not a usable zip file ({e}).')
            st['name'] = name
            with open(USB_INFO, 'w') as f: json.dump(st, f)
            usb_insert()
    finally:
        if os.path.exists(tmp): os.unlink(tmp)

MODS_DIR = os.path.join(OUT, 'mods')            # the user's FMods zips until they are installed (tools/fmods.py)
MODS = {'step': '', 'error': '', 'done': '', 'unit': None}
def mods_zip(kind): return os.path.join(MODS_DIR, kind + '.zip')

def mods_upload(handler, kind):
    """store the FMods Installer ('daemon', MD5-checked) or FMods Tools zip ('tools') once it checks out"""
    n = int(handler.headers.get('Content-Length') or 0)
    if not 0 < n <= 64 << 20: raise ValueError('Choose the zip file you downloaded.')
    os.makedirs(MODS_DIR, exist_ok=True)
    tmp = mods_zip(kind) + '.part'
    try:
        with open(tmp, 'wb') as f:
            while n:
                d = handler.rfile.read(min(n, 1 << 20))
                if not d: raise ValueError('Upload interrupted.')
                f.write(d); n -= len(d)
        fmods.daemon_script(tmp) if kind == 'daemon' else fmods.tools_info(tmp)
        os.replace(tmp, mods_zip(kind))
    finally:
        if os.path.exists(tmp): os.unlink(tmp)
    MODS['error'] = MODS['done'] = ''

def mods_state(check=False):
    if check and not MODS['step']:
        u = fmods.installed_files(FILES)                 # the file pipe: fast, and needs no shell
        if u is not None: MODS['unit'] = u
        else:
            try: MODS['unit'] = fmods.installed(wait=False)
            except OSError as e:
                if 'busy' not in str(e): MODS['unit'] = None    # busy (Terminal page open): keep the last answer
    tools = None
    if os.path.exists(mods_zip('tools')):
        try: tools = fmods.tools_info(mods_zip('tools'))
        except ValueError: pass
    try:
        c = json.load(open(os.path.join(OUT, 'can_state.json')))
        link = bool(c.get('link')) and time.time() - c.get('last_rx', 0) < 10
    except (OSError, ValueError): link = False
    return {'daemon_zip': os.path.exists(mods_zip('daemon')), 'tools_zip': tools, 'unit': MODS['unit'], 'link': link,
            'step': MODS['step'], 'error': MODS['error'], 'done': MODS['done'], 'busy': bool(APPLYING[0])}

def mods_install():
    """FMods Installer straight into /fs/mp, then (if chosen) FMods Tools through it on a USB stick; restarts the unit"""
    if MODS['step'] or APPLYING[0]: raise ValueError('The unit is busy. Wait until it is done.')
    if read('setup_status') or os.path.exists(os.path.join(OUT, 'state.new')):
        raise ValueError('The new unit is still being set up. Try again in a few minutes.')
    try:                                          # the restart needs the car link for a graceful power-off
        c = json.load(open(os.path.join(OUT, 'can_state.json')))
        link = bool(c.get('link')) and time.time() - c.get('last_rx', 0) < 10
    except (OSError, ValueError): link = False
    if not link or get_state()['power'] != 'on': raise ValueError('Start the unit first and wait until its screen shows.')
    # the zips are checked here; what the unit has, in the job (the shell can take minutes to answer on a slow PC)
    zdaemon = fmods.daemon_script(mods_zip('daemon')) if os.path.exists(mods_zip('daemon')) else None
    ztools = fmods.tools_info(mods_zip('tools')) if os.path.exists(mods_zip('tools')) else None
    if not zdaemon and not ztools: raise ValueError('Choose the FMods Installer zip first.')
    def say(s): MODS['step'] = APPLYING[0] = s
    def restart(why):
        say(why); WAKING[0] = time.time(); boot_unit()
        say(why + ' (waiting for the unit, a few minutes)')
        if not fmods.wait_ready():
            raise OSError('After the restart the FMods installer did not run on the unit. Was it stopped hard? '
                          'Install it again.')
    def run():
        try:
            say('Checking the unit')
            try: have = fmods.installed()
            except OSError: raise OSError('The unit\'s shell does not answer (the unit is busy). Try again in a minute.')
            daemon = None if have['daemon'] else zdaemon
            if not have['daemon'] and not daemon: raise OSError('Choose the FMods Installer zip first.')
            tools = ztools if ztools and ztools['modname'] != have['tools'] else None
            if not daemon and not tools:
                MODS['unit'] = have
                MODS['done'] = 'Nothing to do: the FMods installer is on the unit' + \
                    (f' and {have["tools"]} too.' if have['tools'] else '. Add FMods Tools if you want it.')
                return
            if daemon:
                say('Installing the FMods installer'); fmods.install_daemon(daemon)
                restart('Restarting the unit to start the FMods installer')
            if tools:
                say(f'Installing {tools["name"]} {tools["version"]} (from a USB stick)')
                os.makedirs(USB_DIR, exist_ok=True)
                with USB_LOCK:
                    usb_eject(pad=False)
                    st = usbdisk.build(mods_zip('tools'), USB_IMG, 'FMODSTOOLS'); st['name'] = 'FMods Tools'
                    with open(USB_INFO, 'w') as f: json.dump(st, f)
                    time.sleep(20)                         # the HMI settles; the daemon picks the stick up in 2 s
                    usb_insert()
                if not fmods.wait_tools(tools['modname']):
                    raise OSError(f'{tools["name"]} did not finish in time. See the screen of the unit.')
                with USB_LOCK: usb_eject()             # the script then asks for a reboot (vmcu.py power-cycles)
                say(f'{tools["name"]} is installed; the unit restarts')
                t = time.time()
                while time.time() - t < 300 and read('vmcu_power') not in ('off', 'booting'): time.sleep(2)
                if read('vmcu_power') in ('off', 'booting'):
                    WAKING[0] = time.time(); say('The unit restarts (waiting for it, a few minutes)')
                    if not fmods.wait_ready():
                        raise OSError(f'After the restart the FMods installer did not run on the unit.')
                else: restart(f'Restarting the unit to start {tools["name"]}')   # no reboot request came
            MODS['unit'] = fmods.installed()
            MODS['done'] = 'Done. ' + ('The FMods installer runs on the unit' if daemon else '') + \
                (' and ' if daemon and tools else '') + (f'{tools["name"]} {tools["version"]} is installed' if tools else '') + \
                '. Other mods: put them on the USB stick (Unit page); the unit installs them when it sees the stick.'
            for k in ('daemon', 'tools'):
                try: os.remove(mods_zip(k))
                except OSError: pass
        except Exception as e:
            MODS['error'] = str(e) or e.__class__.__name__
        finally:
            MODS['step'] = APPLYING[0] = ''
    MODS['error'] = MODS['done'] = ''
    say('Starting'); threading.Thread(target=run, daemon=True).start()

# Room for apps and mods (Features page): a larger /fs/images for the unit in use (tools/disk.py). The unit is shut down
# the normal way (as the Power card does), the new partition added, the unit started and made to copy /fs/images onto
# it, shut down again, the partitions switched and the unit started. On the slow Windows PC each start takes minutes.
DISK = {'step': '', 'error': '', 'done': ''}
def link_up():
    try:
        c = json.load(open(os.path.join(OUT, 'can_state.json')))
        return bool(c.get('link')) and time.time() - c.get('last_rx', 0) < 10 and get_state()['power'] == 'on'
    except (OSError, ValueError): return False
def disk_state():
    g, half = disk.size_gib()
    return {**DISK, 'gib': g, 'half': half, 'sizes': [x for x in disk.SIZES if x > g] if g == disk.STOCK else [],
            'new_gib': features.images_gb(), 'new_sizes': features.IMAGES_SIZES, 'busy': bool(DISK['step'] or APPLYING[0])}
def unit_off(limit=1800):
    """graceful shutdown; returns once QEMU has ended"""
    if get_state()['vm']:
        with open(os.path.join(OUT, 'vmcu_cmd'), 'w') as f: f.write('shutdown')
    t = time.time()
    while get_state()['vm']:
        if time.time() - t > limit: raise OSError('The unit did not shut down.')
        time.sleep(3)
    time.sleep(3)                                          # QEMU closes its disk files as it ends
def unit_on(limit=1800):
    """start the unit; returns once its shell answers"""
    WAKING[0] = time.time(); boot_unit(); t = time.time()
    while time.time() - t < limit:
        if link_up():
            try: fmods.guest('echo ok'); return
            except OSError: pass
        time.sleep(5)
    raise OSError('The unit did not start.')
def disk_grow(gib):
    if DISK['step'] or MODS['step'] or APPLYING[0]: raise ValueError('The unit is busy. Wait until it is done.')
    if read('setup_status') or os.path.exists(os.path.join(OUT, 'state.new')):
        raise ValueError('The new unit is still being set up. Try again in a few minutes.')
    if disk.size_gib()[0] != disk.STOCK: raise ValueError('/fs/images has been made larger already.')
    try: disk.check_room(gib)
    except disk.Problem as e: raise ValueError(str(e))
    if not link_up(): raise ValueError('Start the unit first and wait until its screen shows.')
    def say(t): DISK['step'] = APPLYING[0] = t
    def run():
        staged = False
        try:
            say('Shutting the unit down (it saves its settings first)'); unit_off()
            say(f'Adding {gib} GB for /fs/images'); disk.stage(gib); staged = True
            say('Starting the unit to copy /fs/images (a few minutes)'); unit_on()
            say('Copying /fs/images to the new space (a few minutes)')
            # (chkqnx6fs first took over 13 minutes on the slow PC for 4 GB: mounting it is the check)
            out = fmods.guest(*disk.copy_commands(),
                              timeout=3600)
            with open(os.path.join(OUT, 'logs', 'disk.log'), 'a') as f: f.write(f'--- {time.ctime()} grow to {gib} GB\n{out}\n')
            files = re.search(r'^@FILES\s+(\d+)\s+(\d+)', out, re.M)
            # the running unit may add or drop a file meanwhile: an error from cp, or fewer files, is what counts
            if '@MOUNTED' not in out or '@COPIED' not in out or not files or int(files[2]) < int(files[1]) or 'cp:' in out:
                raise OSError('Copying /fs/images did not work: ' + ' '.join(out.split()[-40:]))
            say('Shutting the unit down to switch to the new space'); unit_off()
            disk.switch(); staged = False
            say('Starting the unit'); unit_on()
            DISK['done'] = f'Done: /fs/images has {gib} GB now.'
        except Exception as e:
            DISK['error'] = str(e) or e.__class__.__name__
            if staged:                                     # back to the stock /fs/images, nothing lost
                try:
                    say('Putting /fs/images back as it was'); unit_off(); disk.cancel(); unit_on()
                except Exception as e2: DISK['error'] += f' (and undoing it: {e2})'
        finally: DISK['step'] = APPLYING[0] = ''
    DISK['error'] = DISK['done'] = ''
    say('Starting'); threading.Thread(target=run, daemon=True).start()

# Snapshots page (tools/snapshots.py). The unit is off for the copy, and started again if it was on.
SNAP = {'step': '', 'error': '', 'done': ''}
SNAP_LOCK = threading.Lock()
def snap_state():
    return {**SNAP, 'snapshots': snapshots.entries(), 'on': get_state()['vm'], 'free': shutil.disk_usage(OUT).free,
            'size': os.path.getsize(snapshots.path('state.qcow2')) if os.path.exists(snapshots.path('state.qcow2')) else 0,
            'busy': bool(SNAP['step'] or DISK['step'] or MODS['step'] or APPLYING[0])}
def snap_job(req):
    """{"save": name} | {"restore": id}: checked here, done in a thread"""
    with SNAP_LOCK:
        if SNAP['step'] or DISK['step'] or MODS['step'] or APPLYING[0]: raise ValueError('The unit is busy. Wait until it is done.')
        on, saving = get_state()['vm'], 'save' in req
        if get_state()['power'] == 'booting': raise ValueError('The unit is starting. Wait until its screen shows.')
        if saving:
            name = snapshots.clean_name(req['save']); snapshots.check_save()
            if on and not link_up(): raise ValueError('The unit cannot be shut down yet. Wait until its screen shows.')
        else: sid = req['restore']; name = snapshots.info(sid)['name']; snapshots.check_restore(sid)
        SNAP.update(error='', done='', step='Starting'); APPLYING[0] = 'snapshot'
    def say(t): SNAP['step'] = APPLYING[0] = t
    def run():
        try:
            if on and saving: say('Shutting the unit down (it saves its settings first)'); unit_off()
            elif on:                                       # what it has not saved goes anyway: cut the power
                say('Switching the unit off'); set_state({'battery': 'off'}); unit_off(60)
            failed = None
            try:
                if saving: snapshots.save(name, lambda p: say(f'Copying ({p} %)'))
                else: snapshots.restore(sid, lambda p: say(f'Copying ({p} %)')); ASB_DIRTY[0] = False
            except Exception as e: failed = e              # the unit is as it was: start it all the same
            try:
                if on: say('Starting the unit'); unit_on()
            finally:
                if failed: raise failed
            SNAP['done'] = f'Saved: {name}' if saving else f'The unit is back at: {name}'
        except Exception as e: SNAP['error'] = str(e) or e.__class__.__name__
        finally: SNAP['step'] = APPLYING[0] = ''
    threading.Thread(target=run, daemon=True).start()
def snap_change(req):
    """{"rename": id, "name": ...} | {"delete": id} | see snap_job"""
    if not isinstance(req, dict): raise ValueError('Nothing to do.')
    if 'save' in req or 'restore' in req: snap_job(req)
    elif SNAP['step']: raise ValueError('The unit is busy. Wait until it is done.')
    elif 'rename' in req: snapshots.rename(req['rename'], req.get('name'))
    elif 'delete' in req: snapshots.delete(req['delete'])
    else: raise ValueError('Nothing to do.')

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
    if time.time() - WAKING[0] < 20 or SNAP['step']: return      # (a snapshot needs the unit off, and starts it itself)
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
def _cstr(b, utf16=False):
    """a zero-terminated string: Latin-9 (close enough to Latin-1 for street names) or UTF-16LE"""
    if utf16:
        n = next((i for i in range(0, len(b) - 1, 2) if b[i] == b[i + 1] == 0), len(b) & ~1)
        return b[:n].decode('utf-16-le', 'replace')
    return b.split(b'\0', 1)[0].decode('latin-1')

# Message layouts found by capturing a route and USB playback (2026-12-20); data = [msg id, group, ...]:
#   22 U 00 D B 01 A M   guidance, ~1/s. U: 03 tenths of a mile, 02 hundredths of a mile, 06 steps of 5 yards, 01
#                        tenths of a kilometre, 04 steps of 5 metres (SYNC set to km), 07 at
#                        the turn. B: 0xff -> 0 as the turn comes closer. A: direction of the turn, 0..255 = a full
#                        circle, counter-clockwise from straight on (0x40 left and 0xc0 right, checked against the
#                        unit's screen; other values not checked). M: 03 turn, 04 follow the road; 0x10 no turn to show (route set, car not on it
#                        yet or recalculating); 0x23 / 0x25 no route.
#   ad 22 01 E 01 v txt  current road (78 22: the same, cut to about 19 characters). E: 1 Latin-9, 0 UTF-16.
#   ac 00 01 txt         road after the turn (20 00: the same, cut to about 20 characters).
#   b3 17 01 01 S 02 01  media: artist, title, source (79 17 the same); sent when the track changes, not on pause.
#   4f xx / b2 50 ...    phone call state / caller (layout of the caller record not checked yet).
# 06: 26 = 130 yd, 4 = 20 yd and 04: 16 = 80 m on the unit's screen; 01 (sent with no route in km, as 03 is in miles)
# taken to be tenths of a kilometre by that likeness
NAV_UNITS = {0x03: (0.1, 'mi'), 0x02: (0.01, 'mi'), 0x06: (5, 'yd'), 0x01: (0.1, 'km'), 0x04: (5, 'm')}
def cluster_decode(code, data, st):
    m = data[0]
    if code in (0xC0, 0x41):
        n = st.setdefault('nav', {})
        if m == 0x22 and len(data) >= 8:
            u, d, bar, a, kind = data[1], data[3], data[4], data[6], data[7]
            n['active'] = kind < 0x10; n['route'] = kind not in (0x23, 0x25)
            if not n['route']: n.update(road='', next='')
            scale = NAV_UNITS.get(u)
            n['dist'] = ('Now' if u == 0x07 else ('%g %s' % (round(d * scale[0], 2), scale[1]) if scale
                         else '%d (unit %02X)' % (d, u)))
            n.update(now=u == 0x07, bar=bar / 255, dir=a, kind=kind)
        elif m in (0xAD, 0x78) and len(data) >= 6:
            if m == 0xAD or not n.get('road'): n['road'] = _cstr(data[6:], data[3] == 0)
        elif m in (0xAC, 0x20) and len(data) >= 3:
            if m == 0xAC or not n.get('next'): n['next'] = _cstr(data[3:])
    elif code in (0xB7, 0x56, 0x42) and m in (0xB3, 0x79) and data[1:2] == b'\x17' and len(data) >= 7:
        parts = [p.decode('latin-1') for p in data[7:].split(b'\0')]
        parts = (parts + ['', '', ''])[:3] if len(parts) >= 3 else ['', parts[0], ''] if parts else ['', '', '']
        st['media'] = {'artist': parts[0], 'title': parts[1], 'source': parts[2]}
    elif code in (0xB6, 0x43):
        p = st.setdefault('phone', {})
        if m == 0x4F and len(data) >= 2: p['state'] = data[1]
        elif m == 0xB2: p['caller'] = ' '.join(_texts(data[1:]))

CL_LOCK = threading.Lock()
CL = {'off': 0, 'ino': None, 'latest': {}, 'recent': [], 'open': False, 'state': {}}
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

PORTS_LOCK = threading.Lock()
def ports_state():
    """the port forwarding list, what QEMU really forwards, and the unit's open ports"""
    rules, out = ports.load(), {'running': False, 'wifi': features.running().get('wifi', False), 'connected': None, 'open': None, 'firewall': None}
    try: on = ports.active('\n'.join(hmp_all('info usernet'))); out['running'] = True
    except OSError: on = []
    if out['running']:
        try:
            routes, text = FILES.net('routes'), FILES.net('ports')
            if routes is not None: out['connected'] = ports.connected(routes)
            if text is not None: out['open'] = ports.listening(text)
        except OSError: pass                                 # starting, suspended, or an older helper
    allowed = None
    if out['connected']:
        try: allowed = ports.firewall(FILES.net('firewall') or '', FILES.net('rules') or '')
        except OSError: pass
    out['firewall'] = allowed and [f'{a}' if a == b else f'{a}-{b}' for p, a, b in allowed if p == 'tcp']
    for r in rules:
        r['blocked'] = ports.blocked(allowed, r['proto'], r['unit'])
        r['active'] = any(ports.same(r, o) and r['unit'] == o['unit'] for o in on)
        if not r['active']: r['problem'] = ports.problem(r['proto'], r['host']) or ''
    taken = [r['host'] for r in rules]
    for o in out['open'] or []:
        o['forwarded'] = [r['host'] for r in rules if r['proto'] == 'tcp' and r['unit'] == o['port']]
        o['blocked'] = ports.blocked(allowed, 'tcp', o['port'])
        if not o['local'] and not o['forwarded'] and not o['blocked']: o['suggest'] = ports.suggest('tcp', o['port'], taken)
    return {'rules': rules, **out}

def ports_change(req):
    """{"action": "add"|"remove"|"retry", "proto", "host", "unit"}; also while the unit runs"""
    with PORTS_LOCK:
        new, rules = ports.entry(req), ports.load()
        try: on = ports.active('\n'.join(hmp_all('info usernet')))
        except OSError: on = None                            # not running: run.py does it at the next start
        here = [r for r in rules if ports.same(r, new)]
        if req.get('action') == 'remove':
            if on and any(ports.same(new, o) for o in on): hmp('hostfwd_remove wifi-uplink %s:127.0.0.1:%d' % (new['proto'], new['host']))
            ports.save([r for r in rules if not ports.same(r, new)]); return
        if req.get('action') not in ('add', 'retry'): raise ValueError('Nothing to change.')
        if req['action'] == 'add':
            if here: raise ValueError(f"Port {new['host']} of this computer is already in the list.")
            if len(rules) >= ports.MAX: raise ValueError(f'Forward up to {ports.MAX} ports.')
        elif not here or here[0] != new: raise ValueError('This entry is no longer in the list.')
        elif on and new in on: return
        why = ports.problem(new['proto'], new['host'])
        if why:
            other = ports.suggest(new['proto'], new['unit'], [r['host'] for r in rules])
            raise ValueError(why + (f' Port {other} is free.' if other else ''))
        if on is not None and features.running().get('wifi'):
            hmp('hostfwd_add wifi-uplink ' + ports.argument(new))
            if new not in ports.active('\n'.join(hmp_all('info usernet'))): raise ValueError('QEMU could not forward this port.')
        if not here: ports.save(rules + [new])

def cluster_state():
    """Reads out/cluster.jsonl incrementally. A street name is sent once, at route start, while keep-alives
    repeat every few seconds, so state is kept per (code, sub-type = first data byte), not per code, and is
    not limited to a tail of the file. An empty text for a sub-type clears it."""
    path = os.path.join(OUT, 'cluster.jsonl')
    try: st = os.stat(path)
    except OSError: st = None
    if st is None or st.st_ino != CL['ino'] or st.st_size < CL['off']:     # new boot: vmcu.py recreated it
        CL.update(off=0, ino=st and st.st_ino, latest={}, recent=[], open=False, state={})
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
            try: cluster_decode(code, data, CL['state'])
            except (IndexError, ValueError): pass
        del CL['recent'][:-15]
    return {'open': CL['open'] or bool(CL['latest']), 'latest': sorted(CL['latest'].values(), key=lambda e: -e['t']),
            'recent': CL['recent'][::-1], **CL['state']}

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
            'screens': [[k, v['title']] for k, v in features.SCREENS.items()], 'restart_needed': run != features.load(), 'applying': APPLYING[0]}

def i2c_state(): return {**chips.state(get_state()['vm']), 'applying': APPLYING[0]}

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
    """apply a saved AsBuilt or another screen: full restart (QEMU, glhost, vmcu.py) so the firmware re-reads the AsBuilt.
    Two passes: SYNC asks for the AsBuilt early in the first one (VS_DiagService OID request) and stores it (DPS, persistent
    out/state.qcow2), but the HMI starts with the design it saved at its last shutdown (theme in ALPersistence/
    SourceSettings.ini) and changes it while it runs, which can crash it (ViewManager::widgetLoaded race) or scramble its
    home screen. It saves the new design only if it has run with it: so wait for its pictures, then restart again."""
    ASB_DIRTY[0] = False; WAKING[0] = time.time(); APPLYING[0] = 'restarting (1/2)'
    logs = [os.path.join(OUT, 'logs', n) for n in ('vmcu.log', 'glhost.log')]
    def run():
        # synemu.py (Windows) adds to the logs, start.sh starts new ones
        old = [os.path.getsize(p) if hostipc.WINDOWS and os.path.exists(p) else 0 for p in logs]
        def seen(n, test):
            try:
                with open(logs[n], errors='replace') as f:
                    f.seek(old[n]); return any(test(l) for l in f)
            except OSError: return False
        def wait(n, test, limit):
            while time.time() - t < limit:
                if seen(n, test): return True
                time.sleep(2)
        boot_unit(); t = time.time()
        if wait(0, lambda l: 'DATA port 38 msg 0x02' in l and len(l) > 400, 240):
            APPLYING[0] = 'storing AsBuilt'
            wait(1, lambda l: 'eglSwapBuffers 3 ' in l, 900)                   # the HMI draws
            time.sleep(min(max(60, time.time() - t), 300))                     # and settles: longer on a slow computer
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

# Terminal page: the unit's root shell on UART4 (out/shell2.sock). The other serial shell (/dev/ser1 = the console) is
# no use for typing: the DAB client reads that port too and takes most keys. UART4 is also where sh.py and the Mods
# installer run their commands, and QEMU serves one client at a time, so this server shares it: the terminal holds the
# port only while a Terminal page is open, and steps aside while fmods.guest() runs (take/give). Status checks don't
# take it from an open page; an install does (Ctrl-C first). Output is kept in a ring so a page that comes later (or
# reloads) sees the recent screen. GET /api/term?after=N long-polls for output past byte N (base64); POST
# /api/term/input sends keys. Only this server's own pages may use it (same_site), as it is a root shell.
class Term:
    KEEP, IDLE = 256 << 10, 30
    def __init__(self):
        self.buf = bytearray(); self.end = 0; self.sock = None; self.cv = threading.Condition(); self.used = 0
        self.paused = False
        threading.Thread(target=self.run, daemon=True).start()
    def wanted(self): return not self.paused and time.time() - self.used < self.IDLE
    def run(self):
        while True:
            if not self.wanted(): time.sleep(0.3); continue
            try: s = hostipc.connect('shell2', 2.0)
            except OSError: time.sleep(2); continue
            s.settimeout(0.5)
            with self.cv: self.sock = s; self.cv.notify_all()
            try:
                while self.wanted():
                    try: d = s.recv(65536)
                    except socket.timeout: continue
                    if not d: break                          # QEMU quit (the unit was stopped or restarts)
                    with self.cv:
                        self.buf += d; self.end += len(d)
                        if len(self.buf) > self.KEEP: del self.buf[:len(self.buf) - self.KEEP]
                        self.cv.notify_all()
            except OSError: pass
            with self.cv: self.sock = None; self.cv.notify_all()
            try: s.close()
            except OSError: pass
            if self.wanted(): time.sleep(2)
    def read(self, after, up=None, wait=20):
        """output past byte `after`; returns early when the connection state differs from `up` (the page's)"""
        self.used = time.time(); t = time.time() + wait
        with self.cv:
            while (self.end <= after and time.time() < t and (after >= 0 or not self.buf)
                   and (up is None or up == (self.sock is not None))):
                self.cv.wait(t - time.time())
            start = self.end - len(self.buf)
            if after < 0 or after < start or after > self.end: after = start   # first call, fell behind, or a new unit
            return {'off': self.end, 'data': base64.b64encode(bytes(self.buf[after - start:])).decode(),
                    'up': self.sock is not None, 'busy': self.paused}
    def write(self, data):
        self.used = time.time()
        with self.cv: s = self.sock
        if s is None: raise OSError('The Mods installer is using the shell; try again in a moment.' if self.paused
                                    else 'The unit is not running.')
        s.sendall(data)
    def take(self, force):
        """fmods.guest() wants the port: False if a page is using it and this is only a check"""
        with self.cv:
            if self.sock is not None and not force: return False
            self.paused = True
            if self.sock is not None:
                try: self.sock.sendall(b'\x03')            # whatever was typed or running: cancel it
                except OSError: pass
            t = time.time() + 5
            while self.sock is not None and time.time() < t: self.cv.wait(0.5)
        return True
    def give(self):
        self.paused = False
TERM = Term(); fmods.HOOK.update(take=TERM.take, give=TERM.give)

# ---- Files page: the unit's files through the board model's file pipe (tools/qfiles.py, src/shim/files.c).
# Root access to the whole unit, so like the Terminal only this server's own pages may use it (same_site), and
# every change needs the X-Synemu: files header.
FILES = qfiles.Client(timeout=60)
RAM_MB = 2016                                                # what QNX has of the board's 2 GB
LOAD = {'lock': threading.Lock(), 'last': None, 'next': 0, 'state': {}}
def load_state():
    """how busy the unit's own CPUs are and its free memory, from QNX (op 9 of the file helper); {} when it does not answer.
    Asked at most every 1.5 s, however many pages are open; after no answer (starting, suspended) every 5 s."""
    with LOAD['lock']:
        if time.time() < LOAD['next']: return LOAD['state']
        LOAD['next'] = time.time() + 1.5
        try: new = FILES.load()
        except OSError:
            LOAD.update(last=None, state={}, next=time.time() + 5); return {}
        if new is None: return LOAD['state']                 # a file is being copied
        old, LOAD['last'] = LOAD['last'], new
        if old and new[0] > old[0]:
            cpus = 1 if features.paced(features.running()) else 2
            busy = [1 - (new[i] - old[i]) / (new[0] - old[0]) for i in range(1, 1 + cpus)]
            LOAD['state'] = {'cpu': [round(100 * min(max(b, 0), 1)) for b in busy], 'free': new[3] >> 20, 'total': RAM_MB, 'host': hostload.state()}
        else: LOAD['state'] = {}
        return LOAD['state']
def radio_tell(what):
    """to the emulated car radio (vmcu.py)"""
    with open(os.path.join(OUT, 'vmcu_set'), 'a') as f: f.write('radio %s\n' % what)
def radio_state(country):
    st = radio.load()
    try:
        st['source'], cat = radio.catalogue()
        st['countries'] = {c: sum(len(f) for f in pis.values()) for c, pis in cat.items()}
        if country: st['available'] = cat.get(country, {}); st['typical'] = radio.typical(cat, country)
    except Exception as e:                                # no firmware yet, or a table of another kind: typed stations still work
        st.update(source=None, countries={}, error=str(e))
    return st
def radio_source(which):
    """Take the station table of the running unit (it can be newer than the firmware's), or the firmware's again"""
    if which == 'unit':
        tmp = radio.UNIT_DB + '.tmp'
        with open(tmp, 'wb') as f: FILES.read('/fs/mp/' + radio.DB_PATH, f)
        with open(tmp, 'rb') as f: radio.rows(f.read())   # readable?
        hostipc.replace(tmp, radio.UNIT_DB)
    elif os.path.exists(radio.UNIT_DB): os.unlink(radio.UNIT_DB)
def files_path(p):
    """a full path in the unit (guest paths use / on every host)"""
    if not isinstance(p, str) or not p.startswith('/') or '\0' in p or len(p) > 1000:
        raise ValueError('Give a full path (starting with /).')
    return posixpath.normpath(p)
def files_writable(path):
    """mount the read-only system partition writable until the next start (only /fs/mp is read-only)"""
    if not (path == '/fs/mp' or path.startswith('/fs/mp/')): raise ValueError('Only /fs/mp can be made writable.')
    out = fmods.guest('mount -uw /fs/mp && echo @RW', timeout=120)
    if '@RW' not in out: raise OSError('The unit did not make /fs/mp writable: ' + out.strip()[-200:])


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
    def same_site(self):
        """a request from this server's own pages: the Host is this machine (no DNS rebinding) and any Origin is ours.
        The POST also needs a custom header, which other sites can't send without a preflight this server never allows."""
        host = (self.headers.get('Host') or '').rsplit(':', 1)[0]
        if host not in ('127.0.0.1', 'localhost', '[::1]'): return False
        o = self.headers.get('Origin')
        return o is None or urlparse(o).netloc == self.headers.get('Host')
    def do_HEAD(self):                                # asked first by some browser launchers (GNOME's gio open)
        self.do_GET()
    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ('/terminal', '/terminal.html'):
            return self.send(200, open(os.path.join(HERE, 'terminal.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path.startswith('/vendor/xterm/') and os.path.basename(u.path) in ('xterm.js', 'xterm.css', 'addon-fit.js'):
            n = os.path.basename(u.path)
            return self.send(200, open(os.path.join(HERE, 'vendor', 'xterm', n), 'rb').read(),
                             'text/css' if n.endswith('.css') else 'text/javascript', {'Cache-Control': 'max-age=86400'})
        if u.path == '/api/term':
            if not self.same_site(): return self.send(403, b'{}')
            q = parse_qs(u.query); after = int(q.get('after', ['-1'])[0] or -1)
            up = {'0': False, '1': True}.get(q.get('up', [''])[0])
            # A quiet Lite shell needs the page to request a prompt as soon as it connects.
            if after < 0 and up is None and features.running().get('lite'): up = False
            return self.send(200, json.dumps(TERM.read(after, up)).encode())
        if u.path in ('/files', '/files.html'):
            return self.send(200, open(os.path.join(HERE, 'files.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/api/files', '/api/files/get'):
            if not self.same_site(): return self.send(403, b'{"error":"Open the Files page on this computer."}')
            q = parse_qs(u.query)
            try:
                path = files_path(q.get('path', [''])[0])
                if u.path == '/api/files':
                    return self.send(200, json.dumps({'path': path, 'entries': FILES.list(path)}).encode())
                info = FILES.stat(path)
                if info['type'] != 'f': raise ValueError('Only files can be downloaded.')
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(404 if 'No such' in str(e) else 503, json.dumps({'error': str(e)}).encode())
            name = os.path.basename(path).replace('"', '_')
            self.send_response(200); self.send_header('Content-Type', 'application/octet-stream')
            self.send_header('Content-Length', str(info['size'])); self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Disposition', f'attachment; filename="{name}"'); self.end_headers()
            if self.command == 'HEAD': return
            try:
                if FILES.read(path, self.wfile, info['size']) != info['size']: self.close_connection = True
            except OSError: self.close_connection = True     # the browser sees a cut-off download
            return
        if u.path in ('/', '/index.html'):
            return self.send(200, open(os.path.join(HERE, 'index.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/bezel.webp', '/climate.webp'):
            return self.send(200, open(os.path.join(HERE, u.path[1:]), 'rb').read(), 'image/webp')
        if u.path == '/bezel-portrait.svg':
            return self.send(200, open(os.path.join(HERE, 'bezel-portrait.svg'), 'rb').read(), 'image/svg+xml')
        if u.path == '/frame':
            after = int(parse_qs(u.query).get('after', ['0'])[0])
            with FLOCK: fr = FRAMES.get(after)
            if not fr: return self.send(204, b'')
            seq, data, w, h = fr
            return self.send(200, data, 'application/octet-stream', {'X-Seq': seq, 'X-W': w, 'X-H': h})
        if u.path == '/state':
            return self.send(200, json.dumps(get_state()).encode())
        if u.path in ('/mods', '/mods.html'):
            return self.send(200, open(os.path.join(HERE, 'mods.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/load':                         # the unit's own CPU load and memory
            return self.send(200, json.dumps(load_state()).encode())
        if u.path == '/api/disk':
            return self.send(200, json.dumps(disk_state()).encode())
        if u.path in ('/snapshots', '/snapshots.html'):
            return self.send(200, open(os.path.join(HERE, 'snapshots.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/snapshots':
            return self.send(200, json.dumps(snap_state()).encode())
        if u.path == '/api/mods':
            return self.send(200, json.dumps(mods_state(check='check' in parse_qs(u.query, keep_blank_values=True))).encode())
        if u.path in ('/features', '/features.html'):
            return self.send(200, open(os.path.join(HERE, 'features.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/features':
            return self.send(200, json.dumps(features_state()).encode())
        if u.path in ('/i2c', '/i2c.html'):
            return self.send(200, open(os.path.join(HERE, 'i2c.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/i2c':
            return self.send(200, json.dumps(i2c_state()).encode())
        if u.path == '/api/i2c/log':
            return self.send(200, json.dumps(chips.transfers()).encode())
        if u.path in ('/asbuilt', '/asbuilt.html'):
            return self.send(200, open(os.path.join(HERE, 'asbuilt.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/radio', '/radio.html'):
            return self.send(200, open(os.path.join(HERE, 'radio.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/can', '/can.html'):
            return self.send(200, open(os.path.join(HERE, 'can.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path in ('/network', '/network.html', '/wifi', '/wifi.html'):     # /wifi: its name until v0.20
            return self.send(200, open(os.path.join(HERE, 'network.html'), 'rb').read(), 'text/html; charset=utf-8')
        if u.path == '/api/ports': return self.send(200, json.dumps(ports_state()).encode())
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
        if u.path == '/api/radio':                        # FM stations: the choice, and which countries there are
            return self.send(200, json.dumps(radio_state(parse_qs(u.query).get('country', [''])[0])).encode())
        if u.path == '/api/asbuilt':
            return self.send(200, json.dumps(asbuilt_state()).encode())
        if u.path == '/api/usb':
            return self.send(200, json.dumps(usb_state()).encode())
        if u.path == '/api/phone':                        # ?devices=1 also lists the host's USB devices
            return self.send(200, json.dumps(phone_state('devices=1' in (u.query or ''))).encode())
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
        if u.path == '/api/term/input':                   # body: the keys, as bytes
            if not self.same_site() or self.headers.get('X-Synemu') != 'term': return self.send(403, b'{}')
            data = self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 1 << 16))
            try: TERM.write(data)
            except OSError as e: return self.send(503, json.dumps({'error': str(e)}).encode())
            return self.send(200, b'{}')
        if u.path.startswith('/api/files/'):
            if not self.same_site() or self.headers.get('X-Synemu') != 'files': return self.send(403, b'{}')
            q, path = parse_qs(u.query), None
            try:
                if u.path == '/api/files/put':                # body: the file itself (?path=/folder/name)
                    path, n = files_path(q.get('path', [''])[0]), int(self.headers.get('Content-Length') or 0)
                    FILES.write(path, self.rfile, n)
                    return self.send(200, json.dumps({'path': path, 'size': n}).encode())
                req = self.body()
                if not isinstance(req, dict): raise ValueError('Bad request.')
                path = files_path(req.get('from') if u.path == '/api/files/rename' else req.get('path'))
                if u.path == '/api/files/mkdir': FILES.mkdir(path)
                elif u.path == '/api/files/new':
                    try: FILES.stat(path); raise ValueError('Something with that name is already there.')
                    except qfiles.Error as e:
                        if 'No such' not in str(e): raise
                    FILES.write(path, None, 0)
                elif u.path == '/api/files/delete': FILES.remove(path, tree=req.get('tree') is True)
                elif u.path == '/api/files/rename': FILES.rename(path, files_path(req.get('to')))
                elif u.path == '/api/files/writable': files_writable(path)
                else: return self.send(404, b'{}')
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e:
                self.close_connection = True                  # an upload may have stopped half way through its body
                # /fs/mp is mounted read-only. Creating something there fails with "No such file", not "Read-only".
                ro = 'Read-only' in str(e) or ('No such' in str(e) and u.path in ('/api/files/put', '/api/files/new', '/api/files/mkdir')
                                                and (path or '').startswith('/fs/mp/'))
                return self.send(409, json.dumps({'error': str(e), 'readonly': ro}).encode())
            return self.send(200, b'{}')
        if u.path == '/api/usb/upload':                   # body: the zip file itself (?name=...)
            name = os.path.basename(parse_qs(u.query).get('name', ['stick.zip'])[0]) or 'stick.zip'
            try: usb_upload(self, name)
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(503, json.dumps({'error': usb_error(e)}).encode())
            return self.send(200, json.dumps(usb_state()).encode())
        if u.path == '/api/mods/upload':                  # body: an FMods zip (?kind=daemon|tools)
            kind = parse_qs(u.query).get('kind', [''])[0]
            if kind not in ('daemon', 'tools'): return self.send(400, b'{"error":"Unknown package."}')
            try: mods_upload(self, kind)
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(mods_state()).encode())
        try: req = self.body()
        except ValueError: return self.send(400, b'{}')
        if u.path == '/api/pad':                          # gamepad state from the Unit page's keyboard mapping
            if not isinstance(req, dict): return self.send(400, b'{}')
            if isinstance(req.get('plug'), bool):         # {"plug": true|false}: keyboard control on or off
                PAD['want'] = req['plug']
                try: pad_plug() if PAD['want'] else pad_unplug()
                except OSError as e: return self.send(503, json.dumps({'error': f'The unit is not running ({e}).'}).encode())
                return self.send(200, json.dumps(usb_state()).encode())
            try: pad_send(req)
            except (OSError, ValueError, TypeError) as e: return self.send(503, json.dumps({'error': f'No gamepad ({e}).'}).encode())
            return self.send(200, b'{}')
        if u.path == '/api/features':
            allowed = ('sound', 'wifi', 'climate', 'bluetooth') + (('lite',) if features.HAS_MODES else ())
            ch = {k: req[k] for k in allowed if isinstance(req, dict) and isinstance(req.get(k), bool)}
            if isinstance(req, dict) and req.get('screen') in features.SCREENS: ch['screen'] = req['screen']
            if not ch: return self.send(400, b'{"error":"Nothing to change."}')
            try: features.save(**ch)
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(features_state()).encode())
        if u.path == '/api/i2c':                          # see chips.change()
            if not self.same_site(): return self.send(403, b'{"error":"Open the I2C page on this computer."}')
            try: chips.change(req)
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
            return self.send(200, b'{}')
        if u.path == '/api/snapshots':                    # see snap_change()
            if not self.same_site(): return self.send(403, b'{"error":"Open the Snapshots page on this computer."}')
            try: snap_change(req)
            except (ValueError, disk.Problem) as e: return self.send(409, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(snap_state()).encode())
        if u.path == '/api/disk/grow':                    # {"gib": 4|8|16}: a larger /fs/images for this unit
            try: disk_grow(int(req.get('gib') or 0))
            except ValueError as e: return self.send(409, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(disk_state()).encode())
        if u.path == '/api/disk/new':                     # {"gib": n}: /fs/images of a new unit (factory reset)
            if req.get('gib') not in features.IMAGES_SIZES: return self.send(400, b'{"error":"Unknown size."}')
            features.save_images(req['gib']); return self.send(200, json.dumps(disk_state()).encode())
        if u.path == '/api/features/apply':
            new, run = features.load(), features.running()
            if APPLYING[0]: pass
            elif any(new[k] != run[k] for k in ('screen', 'climate')): restart()   # both change the AsBuilt: see restart()
            else: restart_once()
            return self.send(200, json.dumps(features_state()).encode())
        if u.path == '/api/ports':
            try: ports_change(req); return self.send(200, json.dumps(ports_state()).encode())
            except ValueError as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            except OSError as e: return self.send(500, json.dumps({'error': str(e)}).encode())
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
        if u.path == '/api/climate':                      # {"do": name in climate.ACTIONS, "n": steps}: a button of the panel
            if not isinstance(req, dict) or req.get('do') not in climate.ACTIONS or type(req.get('n', 1)) is not int: return self.send(400, b'{}')
            with open(os.path.join(OUT, 'vmcu_set'), 'a') as f: f.write('climate %s %d\n' % (req['do'], req.get('n', 1)))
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
            if 'oat' in req: lines.append('oat %g' % max(-40.0, min(86.5, float(req['oat']))))   # outside temperature, deg C
            if isinstance(req.get('park'), str) and re.fullmatch(r'(clear|[a-z_0-9]{2,6} -?[0-9.]{1,6})', req['park']):
                lines.append('park ' + req['park'])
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
        if u.path == '/api/radio':                        # {"save": {country, stations}} | {"tune": kHz} | {"source": "unit"|"firmware"}
            try:
                if 'save' in req: radio.save(req['save']); radio_tell('load')
                elif 'tune' in req: radio_tell('%d' % int(req['tune']))
                elif 'source' in req: radio_source(req['source'])
                else: raise ValueError('Nothing to do.')
            except (OSError, ValueError, TypeError) as e: return self.send(400, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(radio_state('')).encode())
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
        if u.path == '/api/phone':                        # {"connect": {"bus": 1, "port": "1.2"}} | {"disconnect": true}
            try:
                with USB_LOCK:
                    c = req.get('connect')
                    if isinstance(c, dict) and re.fullmatch(r'\d+(\.\d+){0,6}', str(c.get('port', ''))):
                        phone_connect(int(c.get('bus', 0)), str(c['port']))
                    elif req.get('disconnect'):
                        phone_disconnect()
                        if PAD['want']: pad_plug()
                    else: return self.send(400, b'{}')
            except (OSError, ValueError) as e:
                return self.send(503, json.dumps({'error': f'The phone could not be connected: {e}'}).encode())
            return self.send(200, json.dumps(phone_state()).encode())
        if u.path == '/api/mods/install':
            try: mods_install()
            except ValueError as e: return self.send(409, json.dumps({'error': str(e)}).encode())
            return self.send(200, json.dumps(mods_state()).encode())
        if u.path == '/api/mods/forget':                  # drop a chosen zip: {"kind": "daemon"|"tools"}
            if req.get('kind') in ('daemon', 'tools') and not MODS['step']:
                try: os.remove(mods_zip(req['kind']))
                except OSError: pass
            return self.send(200, json.dumps(mods_state()).encode())
        if u.path == '/api/restart':                      # apply: full restart of the unit (AsBuilt is read at boot)
            if not SNAP['step']: restart()
            return self.send(200, json.dumps({'ok': True}).encode())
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

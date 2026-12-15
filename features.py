#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""features.py: the parts of the unit that can be switched off (config/features.json).

  sound       off: the unit's audio drivers are not started (tools/build_ifs.py), QEMU opens no sound device
  wifi        off: no Wi-Fi chip model (wilink.py), no driver in the unit, no network in QEMU
  images_gb   room for apps and mods (/fs/images) a new unit gets, in GB (tools/disk.py; the stock 1 or 4/8/16)
  navigation  off: AsBuilt says "no navigation" (web/asbuilt.py), so the unit neither loads nor shows it.
              Switched by setup_navigation.py, which adds the maps it needs.

A change takes effect at the next start of the unit (run.py notes what the running unit has in out/features.run).

  features.py menu         ask on the terminal (first launch), save
  features.py get NAME     exit status 0 = on"""
import json, os, sys
ROOT = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(ROOT, 'out')
FILE = os.path.join(ROOT, 'config', 'features.json')
RUN = os.path.join(OUT, 'features.run')
MENU = [('sound', 'Sound', 'the unit plays through your speakers and hears your microphone'),
        ('wifi', 'Wi-Fi', 'the unit can go online through your computer')]
NAMES = ('sound', 'wifi', 'navigation')


def has_maps():
    return all(os.path.exists(os.path.join(OUT, f)) for f in ('maps.qcow2', 'maps_layout.json'))


def read(path):
    try:
        with open(path) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return {k: bool(v) for k, v in d.items() if k in NAMES} if isinstance(d, dict) else {}


def load():
    """the chosen features. Without a choice: everything on, navigation only if maps are installed."""
    maps = has_maps()
    f = {'sound': True, 'wifi': True, 'navigation': maps, **read(FILE)}
    f['navigation'] = f['navigation'] and maps                 # without maps it only shows "Navigation malfunction"
    return f


def running():
    """what the unit was last started with"""
    return {**load(), **read(RUN)}


def write(path, f):
    with open(path + '.tmp', 'w') as o: json.dump(f, o, indent=1)
    os.replace(path + '.tmp', path)


def raw():
    try:
        with open(FILE) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}
def save(**change):
    write(FILE, {**raw(), **{k: bool(v) for k, v in change.items() if k in NAMES}})
IMAGES_DEFAULT, IMAGES_SIZES = 8, (1, 4, 8, 16)
def images_gb():
    """/fs/images size for a new unit (GB)"""
    v = raw().get('images_gb', IMAGES_DEFAULT)
    return v if v in IMAGES_SIZES else IMAGES_DEFAULT
def save_images(gb):
    if gb in IMAGES_SIZES: write(FILE, {**raw(), 'images_gb': gb})
def ask_images():
    while True:
        a = input(f'Room for apps and mods (/fs/images) in GB: 1 (as in the car), 4, 8 or 16? [{images_gb()}] ').strip()
        if not a: return save_images(images_gb())
        if a.isdigit() and int(a) in IMAGES_SIZES: return save_images(int(a))


# ---------- terminal menu ----------
def keys():
    """yields 'up', 'down', 'space', 'enter' from the keyboard"""
    if os.name == 'nt':
        import msvcrt
        while True:
            c = msvcrt.getwch()
            if c in '\x00\xe0': c = {'H': 'up', 'P': 'down'}.get(msvcrt.getwch())
            elif c == '\x03': raise KeyboardInterrupt
            else: c = {' ': 'space', '\r': 'enter', '\n': 'enter'}.get(c)
            if c: yield c
    else:
        import termios, tty
        fd = sys.stdin.fileno(); old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd); buf = ''
            while True:
                b = os.read(fd, 16)
                if not b: raise EOFError
                buf += b.decode('latin1')
                while buf:
                    for s, k in (('\x1b[A', 'up'), ('\x1bOA', 'up'), ('\x1b[B', 'down'), ('\x1bOB', 'down'),
                                 (' ', 'space'), ('\n', 'enter'), ('\r', 'enter')):
                        if buf.startswith(s): buf = buf[len(s):]; yield k; break
                    else:
                        if buf in ('\x1b', '\x1b[', '\x1bO'): break          # rest of an arrow key still to come
                        buf = buf[1:]
        finally: termios.tcsetattr(fd, termios.TCSADRAIN, old)


def ask_lines(f):
    """for terminals without arrow keys"""
    for k, title, what in MENU:
        a = input(f'{title} ({what})? [{"Y/n" if f[k] else "y/N"}] ').strip().lower()
        if a: f[k] = a.startswith('y')
    return f


def menu():
    """first launch: choose the features. Returns at once when there is nobody to ask."""
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()): return
    f = load()
    print('\nWhat should the unit have? Fewer features start faster on a slow computer.')
    print('You can change this later on the Features page of the web interface.')
    print('Navigation needs map files: add it later with ' + ('sync3-setup-navigation.bat' if os.name == 'nt' else './setup-navigation.sh') + '.\n')
    if os.name != 'nt' and os.environ.get('TERM', 'dumb') == 'dumb':
        f = ask_lines(f); save(**{k: f[k] for k, _, _ in MENU}); ask_images(); return
    if os.name == 'nt': os.system('')                           # switches the console's escape sequences on
    print('Up/Down: move   Space: on/off   Enter: continue\n')
    at = 0; n = len(MENU); first = True
    def draw():
        if not first: sys.stdout.write(f'\x1b[{n}A')
        for i, (k, title, what) in enumerate(MENU):
            sys.stdout.write(f'\r\x1b[K{">" if i == at else " "} [{"x" if f[k] else " "}] {title:7} {what}\n')
        sys.stdout.flush()
    draw(); first = False
    for k in keys():
        if k == 'up': at = (at - 1) % n
        elif k == 'down': at = (at + 1) % n
        elif k == 'space': f[MENU[at][0]] = not f[MENU[at][0]]
        else: break
        draw()
    save(**{k: f[k] for k, _, _ in MENU}); print()
    ask_images(); print()


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['menu']:
        try: menu()
        except (KeyboardInterrupt, EOFError): sys.exit('\nstopped')
    elif a[:1] == ['get'] and len(a) == 2 and a[1] in NAMES: sys.exit(0 if load()[a[1]] else 1)
    else: sys.exit(__doc__)

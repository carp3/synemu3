#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""features.py: the parts of the unit that can be switched off (config/features.json).

  sound       off: the unit's audio drivers are not started (tools/build_ifs.py), QEMU opens no sound device
  wifi        off: no Wi-Fi chip model (wilink.py), no driver in the unit, no network in QEMU
  bluetooth   off (the default): no Bluetooth chip (bluetooth.py); the unit's driver waits for one in vain
  lite        one virtual CPU with instruction pacing on Windows and Linux
  images_gb   room for apps and mods (/fs/images) a new unit gets, in GB (tools/disk.py; the stock 1 or 4/8/16)
  climate     the car has a climate control module (climate.py) and SYNC its Climate screen: AsBuilt (web/asbuilt.py)
  screen      the unit's display: panel, size and the AsBuilt values that make SYNC use the design for it (SCREENS)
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
# The older Windows pacing override keeps its original timing and takes precedence.
LEGACY_PACED = os.name == 'nt' and os.environ.get('SYNEMU_WINDOWS_PACED') == '1'
HAS_MODES = (os.name == 'nt' or sys.platform.startswith('linux')) and not LEGACY_PACED
NAMES = ('sound', 'wifi', 'navigation', 'climate', 'bluetooth') + (('lite',) if HAS_MODES else ())
MODES = ('Normal', 'Lite')
# Screen types. panel: the number disp_rsrmgr reports for it (index in its type-name table); graphics: which of the firmware's
# graphics_*.conf; theme, brand: AsBuilt "Visual Design Variants" (DE02 byte 2) and "Brand" (DE00 byte 5 bits 7-6), which
# pick the HMI's design (/fordhmi/themeMappingConfig); splash: AsBuilt "Splash Screen" (DE01 byte 2), the vehicles that have a
# welcome animation of this size (/usr/share/anim), the first is used unless the AsBuilt has another of them. Theme None: all
# three as the AsBuilt says. climate_tab False: the design has no usable Climate screen (the 10" portrait one is an unfinished
# draft that says it is not for production cars), so SYNC only shows what the car's own buttons do. The firmware has the 10" portrait design for Ford only and the landscape one for Lincoln only.
SCREENS = {'8': {'title': '8" (800 x 480)', 'panel': 8, 'size': (800, 480), 'graphics': 'l', 'theme': None},
           '6': {'title': '6.5" (800 x 480)', 'panel': 7, 'size': (800, 480), 'graphics': 'l', 'theme': None},
           '10p': {'title': '10" portrait (800 x 1280)', 'panel': 10, 'size': (800, 1280), 'graphics': 'p', 'theme': 8, 'brand': 0, 'splash': (18, 11), 'climate_tab': False},
           '10l': {'title': '10" landscape (1280 x 800), Lincoln design', 'panel': 9, 'size': (1280, 800), 'graphics': 'l', 'theme': 7, 'brand': 2, 'splash': (17,)}}
SCREEN_DEFAULT = '8'


def added():
    """names of the images setup_navigation.py and setup_voice.py have put on the unit's disk (tools/emmc_grow.py)"""
    try:
        with open(os.path.join(OUT, 'maps_layout.json')) as f: names = [p['name'] for p in json.load(f)['parts']]
    except (OSError, ValueError, KeyError): return []
    return names if os.path.exists(os.path.join(OUT, 'maps.qcow2')) else []
def has_maps(): return any(n.startswith('map_') for n in added())
def has_voice(): return 'voice.img' in added()


def read(path):
    try:
        with open(path) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    if not isinstance(d, dict): return {}
    if 'lite' in d: d['lite'] = d['lite'] is True
    out = {k: bool(v) for k, v in d.items() if k in NAMES}
    if d.get('screen') in SCREENS: out['screen'] = d['screen']
    return out


def load():
    """Normal by default, with sound, Wi-Fi and any installed maps."""
    maps = has_maps()
    f = {'sound': True, 'wifi': True, 'navigation': maps, 'climate': True, 'bluetooth': False, 'screen': SCREEN_DEFAULT, **read(FILE)}
    if HAS_MODES: f.setdefault('lite', False)
    f['navigation'] = f['navigation'] and maps                 # without maps it only shows "Navigation malfunction"
    return f


def running():
    """what the unit was last started with"""
    current = read(RUN)
    if current: current.setdefault('screen', SCREEN_DEFAULT); current.setdefault('climate', False); current.setdefault('bluetooth', False)   # units started before there was a choice
    if current and HAS_MODES: current.setdefault('lite', False)  # units started before Lite existed
    return {**load(), **current}


def paced(f):
    return LEGACY_PACED or f.get('lite', False)


def write(path, f):
    with open(path + '.tmp', 'w') as o: json.dump(f, o, indent=1)
    os.replace(path + '.tmp', path)


def raw():
    try:
        with open(FILE) as f: d = json.load(f)
    except (OSError, ValueError): return {}
    return d if isinstance(d, dict) else {}
def save(**change):
    new = {k: bool(v) for k, v in change.items() if k in NAMES}
    if change.get('screen') in SCREENS: new['screen'] = change['screen']
    write(FILE, {**raw(), **new})
def screen(f=None):
    """the chosen screen type's entry in SCREENS"""
    return SCREENS[(f or load())['screen']]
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
                b = os.read(fd, 1)  # leave keys for the next prompt in the terminal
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


def ask_mode(lite, arrows):
    print('\nPerformance mode')
    print('Normal (default) uses two virtual CPUs. Lite uses one and can slow the guest clock.')
    if not arrows:
        while True:
            answer = input(f'Normal or Lite? [{MODES[lite]}] ').strip().lower()
            if not answer: return lite
            if answer in ('normal', 'n', 'lite', 'l'): return answer.startswith('l')
    print('Use Up/Down to choose and Enter to continue.')
    def draw():
        for i, name in enumerate(MODES):
            print(f'\r\x1b[K{">" if i == lite else " "} {name}')
        sys.stdout.flush()
    draw()
    for key in keys():
        if key == 'enter': return lite
        if key in ('up', 'down'):
            lite = not lite
            sys.stdout.write('\x1b[2A')
            draw()


def finish_menu(f, arrows):
    choices = {k: f[k] for k, _, _ in MENU}
    if HAS_MODES: choices['lite'] = ask_mode(f['lite'], arrows)
    save(**choices)
    ask_images()


def menu():
    """first launch: choose the features. Returns at once when there is nobody to ask."""
    if not (sys.stdin and sys.stdin.isatty() and sys.stdout.isatty()): return
    f = load()
    print('\nWhat should the unit have? Fewer features start faster on a slow computer.')
    print('You can change this later on the Features page of the web interface.')
    print('Navigation needs map files: add it later with ' + ('sync3-setup-navigation.bat' if os.name == 'nt' else './setup-navigation.sh') + '.\n')
    if os.name != 'nt' and os.environ.get('TERM', 'dumb') == 'dumb':
        return finish_menu(ask_lines(f), False)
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
    finish_menu(f, True); print()


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['menu']:
        try: menu()
        except (KeyboardInterrupt, EOFError): sys.exit('\nstopped')
    elif a[:1] == ['get'] and len(a) == 2 and a[1] in NAMES: sys.exit(0 if load()[a[1]] else 1)
    elif a == ['running-lite']: sys.exit(0 if running().get('lite') else 1)
    else: sys.exit(__doc__)

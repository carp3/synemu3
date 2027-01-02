#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""setup_voice.py: add SYNC's own voice control to the unit (optional; setup-voice.sh on macOS and Linux,
sync3-setup-voice.bat on Windows run it). It needs Ford's voice package, 5U5T-14G391-... (.tar.gz, 16 languages); the unit
keeps its settings and its maps. prepare.py offers the same when that package lies next to the firmware.

  setup_voice.py [PACKAGE]   the package or the folder it is in; without arguments it asks"""
import os, sys
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'tools'))
import emmc_grow, features
from emmc_grow import Problem
from setup_navigation import START, STOP, WIN, ask, clean, unit_running
NEEDS = "Ford's voice package, 5U5T-14G391-... (.tar.gz)"


def find(path):
    """the voice package: path itself, or the newest in the folder `path`; None if there is none"""
    if os.path.isfile(path): return path
    names = sorted(f for f in (os.listdir(path) if os.path.isdir(path) else ())
                   if '14G391' in f.upper() and f.upper().endswith(('.TAR.GZ', '.TGZ')) and not f.startswith('.'))
    return os.path.join(path, names[-1]) if names else None


def install(package):
    folder, name = os.path.split(os.path.abspath(package))
    print('Checking the package (this reads it completely) ...')
    img = next((x for x in emmc_grow.images(folder, name) if x[0] == emmc_grow.VOICE), None)
    if not img: raise Problem(f'{name} is not the voice package: it has no voice.img. Needed: {NEEDS}')
    print(f'Adding voice control to the unit ({img[3] / 2**30:.1f} GB) ...')
    emmc_grow.add_voice(img)
    print('Voice control is installed. The round button beside the unit on the web page starts it, about a minute after the unit is up.')


def offer(folder):
    """prepare.py: ask only when the package is there and somebody can answer. The firmware is ready either way."""
    script = 'sync3-setup-voice.bat' if WIN else './setup-voice.sh'
    p = find(folder)
    try:
        if p and sys.stdin and sys.stdin.isatty():
            print(f"\nOptional: SYNC's own voice control. Its package is here: {os.path.basename(p)}")
            if ask('Add it now? It takes about 2 GB more. [y/N] ').lower().startswith('y'): return install(p)
    except (Problem, EOFError) as e: print(f'Voice control was not added: {e}')
    print(f'Voice control can be added at any time with {script} (needs {NEEDS}).')


def main(a):
    if not all(os.path.exists(os.path.join(features.OUT, f)) for f in ('emmc.qcow2', 'QNX-IFS-emu')):
        raise Problem(f'Set the unit up first: run {"sync3-start.bat" if WIN else "./install.sh and ./start.sh"}, then come back.')
    if unit_running(): raise Problem(f'The unit is running. Stop it first ({STOP}), then run this again.')
    if not a: print(f"SYNC's own voice control (optional). It needs {NEEDS}; tested with 5U5T-14G391-AT.\nIt takes about 2 GB of disk space.")
    if features.has_voice() and not a and not ask('It is installed already. Install it again? [y/N] ').lower().startswith('y'): return
    path = clean(a[0]) if a else ask('The package, or the folder it is in (drag it here and press Enter): ')
    package = find(path) if path else None
    if not package: raise Problem(f'No voice package in {path or "(nothing given)"}. Needed: {NEEDS}')
    install(package); print(f'Start the unit with {START}.')


if __name__ == '__main__':
    if sys.argv[1:2] in (['-h'], ['--help']): sys.exit(__doc__)
    try: main(sys.argv[1:])
    except Problem as e: sys.exit(f'\n{e}')
    except (KeyboardInterrupt, EOFError): sys.exit('\nStopped. Voice control was not added.')

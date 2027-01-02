#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""setup_navigation.py: add navigation to the unit, or switch it off and on (setup-navigation.sh on macOS,
sync3-setup-navigation.bat on Windows run it). Asks for the map packages and the map licence, adds the maps to the
unit's disk (tools/emmc_grow.py), installs the licence and enables navigation in the AsBuilt (features.py).

  setup_navigation.py [MAP_FOLDER [LICENCE]]   without arguments it asks
  setup_navigation.py off | on"""
import os, sys
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, 'tools'))
import features, hostipc, emmc_grow
from emmc_grow import Problem
WIN = os.name == 'nt'
START, STOP = ('sync3-start.bat', 'sync3-stop.bat') if WIN else ('./start.sh', './stop.sh')


def ask(text):
    if not (sys.stdin and sys.stdin.isatty()): return ''
    return clean(input(text))


def clean(p):
    """a path as terminals paste it when a file is dragged in"""
    p = p.strip()
    if len(p) > 1 and p[0] == p[-1] and p[0] in '"\'': p = p[1:-1]
    elif not WIN: p = p.replace('\\ ', ' ')
    return os.path.expanduser(p)


def unit_running():
    try: hostipc.connect('monitor', timeout=2).close(); return True
    except OSError: return False


def licence(folder, given):
    """ask until there is a usable licence or the user skips it"""
    for f in sorted(os.listdir(folder)) if not given else ():      # the licence package is often downloaded with the maps
        if '14G424' in f.upper() or 'licen' in f.lower():
            t = emmc_grow.find_licence(os.path.join(folder, f))
            if t: print(f'Map licence: {f}'); return t
    while True:
        p = given or ask('Map licence (License.txt or its package; Enter = continue without): '); given = None
        if not p:
            print('No licence installed. The map may still show; run this again to add one.'); return None
        t = emmc_grow.find_licence(p) if os.path.isfile(p) else None
        if t: return t
        print(f'No map licence found in {p}. It is a text file with part numbers such as 4U5T-14G421-ABC, separated by commas.')


def main(a):
    if not all(os.path.exists(os.path.join(features.OUT, f)) for f in ('emmc.qcow2', 'QNX-IFS-emu')):
        raise Problem(f'Set the unit up first: run {"sync3-start.bat" if WIN else "./install.sh and ./start.sh"}, then come back.')
    if unit_running(): raise Problem(f'The unit is running. Stop it first ({STOP}), then run this again.')
    if a[:1] in (['on'], ['off']):
        if a[0] == 'on' and not features.has_maps(): raise Problem('No maps are installed yet. Run this without "on" to add them.')
        features.save(navigation=a[0] == 'on')
        print(f'Navigation is {a[0]}. Start the unit with {START}.'); return
    print('Navigation setup\n\nYou need the navigation map packages for Europe that match the unit, in one folder:')
    print('  maps 1U5T-14G421-... (.TAR.GZ), navigation voices 4U5T-14G422-..., and the licence 1U5T-14G424-...')
    print('Tested with the Europe update 3.2.25342. All of it needs about 41 GB of free disk space.')
    print('Navigation is experimental: the map shows on the home screen; the full-screen view may not open.\n')
    if features.has_maps() and not a:
        on = features.load()['navigation']
        print(f'Maps are installed, navigation is {"on" if on else "off"}.')
        c = ask(f'[1] switch navigation {"off" if on else "on"}  [2] replace the maps  [Enter] change nothing: ')
        if c == '1': return main(['off' if on else 'on'])
        if c != '2': return
    folder = clean(a[0]) if a else ask('Folder with the map packages (drag it here and press Enter): ')
    if os.path.isfile(folder): folder = os.path.dirname(os.path.abspath(folder))
    if not os.path.isdir(folder): raise Problem(f'Not a folder: {folder or "(nothing given)"}')
    print('Checking the packages (this reads them completely) ...')
    imgs = emmc_grow.images(folder)
    maps = [x for x in imgs if x[0].startswith('map_')]; names = [x for x in imgs if x[0].startswith('voice_nav_')]
    if not maps: raise Problem(f'No map packages (.TAR.GZ with a map_....img inside) in {folder}')
    print(f'Found {len(maps)} maps and {len(names)} navigation voices{' and voice control' if len(imgs) > len(maps) + len(names) else ''}, {sum(x[3] for x in imgs) / 2**30:.1f} GB.')
    if not any(x[0].startswith('map_comn') for x in maps):
        print('The common map data (map_comn, package 1U5T-14G421-BAN in the tested update) is missing: the map may stay empty.')
    text = licence(folder, clean(a[1]) if len(a) > 1 else None)
    print('Adding the maps to the unit (this takes a while) ...')
    emmc_grow.build(imgs)
    kept = emmc_grow.attach()
    if text:
        with open(emmc_grow.LICENCE, 'w') as f: f.write(text + '\n')
    features.save(navigation=True)
    print('\nDone. Navigation is on' + (' and the licence is installed' if text else '') + '.' + (" The unit's settings were kept." if kept else ''))
    print(f'Start the unit with {START}.')


if __name__ == '__main__':
    if sys.argv[1:2] in (['-h'], ['--help']): sys.exit(__doc__)
    try: main(sys.argv[1:])
    except Problem as e: sys.exit(f'\n{e}')
    except (KeyboardInterrupt, EOFError): sys.exit('\nStopped. Nothing was changed.')

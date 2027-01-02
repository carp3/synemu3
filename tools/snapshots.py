#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Snapshots of the unit: copies of out/state.qcow2 (everything the unit has written since it was new), to go back to.

One folder each in out/snapshots/: state.qcow2, info.json, images.json (tools/disk.py: where a larger /fs/images is) and
asbuilt.json. The unit must be off while one is taken or brought back; web/server.py shuts it down and starts it again.
There are no snapshots of the running unit: the board model's devices cannot save their state.

The layers below the state are not copied, so restore() checks or adapts them:
  - another firmware image: refused (compared by samples of out/ford-emmc.raw);
  - patches of out/emmc.qcow2 changed since: run.py applies the new ones to the restored state (emmc_patch.py --update);
  - maps added or changed since: emmc_grow.attach() puts the state on top of them; maps gone: refused.

  snapshots.py list | save NAME | restore ID | rename ID NAME | delete ID      (unit stopped for save and restore)"""
import hashlib, json, os, re, shutil, sys, time

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
for p in (HERE, ROOT):
    if p not in sys.path: sys.path.insert(0, p)
import disk, emmc_grow, features, hostipc
from emmc_grow import MiB, Problem, run, tool

OUT = emmc_grow.OUT
DIR = os.path.join(OUT, 'snapshots')
ASBUILT = os.path.join(ROOT, 'config', 'asbuilt.json')
KEPT = ('screen', 'climate', 'navigation')      # features that change the AsBuilt: SYNC has stored what follows from them
ID = re.compile(r'\d{8}-\d{6}(-\d+)?')
SPARE = 512 * MiB                                # left free on the computer's disk: the unit needs room to write


def path(*p): return os.path.join(OUT, *p)

def folder(sid):
    d = os.path.join(DIR, sid) if isinstance(sid, str) and ID.fullmatch(sid) else ''
    if not d or not os.path.exists(os.path.join(d, 'info.json')): raise Problem('This snapshot does not exist.')
    return d

def text(p):
    try:
        with open(p) as f: return f.read().strip()
    except OSError: return ''

def info(sid):
    with open(os.path.join(folder(sid), 'info.json'), encoding='utf-8') as f: return json.load(f)

def put_json(p, d):
    with open(p + '.tmp', 'w', encoding='utf-8') as f: json.dump(d, f, indent=1)
    os.replace(p + '.tmp', p)

def clean_name(name):
    name = ' '.join(str(name or '').split())[:80]
    if not name: raise Problem('Give the snapshot a name.')
    return name

def base_id():
    """identifies out/ford-emmc.raw (4 GiB, never written): its first MiB and 64 KiB of every 16 MiB"""
    h = hashlib.sha256()
    with open(path('ford-emmc.raw'), 'rb') as f:
        size = f.seek(0, 2); h.update(str(size).encode()); f.seek(0); h.update(f.read(MiB))
        for o in range(0, size, 16 * MiB): f.seek(o); h.update(f.read(1 << 16))
    return h.hexdigest()

def maps_end():
    parts = disk.maps_parts()
    return max((p['off'] + p['size'] for p in parts), default=0)

def unit_running():
    try: hostipc.connect('monitor', 2).close(); return True
    except OSError: return False

def room(size):
    free = shutil.disk_usage(OUT).free
    if free < size + SPARE:
        raise Problem(f'Not enough space on this computer: {(size + SPARE) / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free.')

def copy(src, dst, progress=None):
    size, done = os.path.getsize(src), 0
    with open(src, 'rb') as a, open(dst, 'wb') as b:
        while True:
            d = a.read(8 * MiB)
            if not d: break
            b.write(d); done += len(d)
            if progress: progress(done * 100 // size)
        b.flush(); os.fsync(b.fileno())

def check_save():
    if not os.path.exists(path('state.qcow2')): raise Problem('There is no unit yet: start it once first.')
    if os.path.exists(path('state.new')) or text(path('setup_status')):
        raise Problem('The new unit is still being set up. Try again in a few minutes.')
    if disk.size_gib()[1]: raise Problem('/fs/images is being made larger. Try again when that is done.')
    room(os.path.getsize(path('state.qcow2')))

def save(name, progress=None):
    """copy the unit's state (unit off); returns the ID"""
    name = clean_name(name); check_save()
    os.makedirs(DIR, exist_ok=True)
    for d in os.listdir(DIR):                                 # left over from a copy that was cut short
        if d.endswith('.part'): shutil.rmtree(os.path.join(DIR, d), ignore_errors=True)
    first = sid = time.strftime('%Y%m%d-%H%M%S'); n = 1
    while os.path.exists(os.path.join(DIR, sid)): n += 1; sid = f'{first}-{n}'
    part = os.path.join(DIR, sid + '.part'); os.mkdir(part)
    try:
        copy(path('state.qcow2'), os.path.join(part, 'state.qcow2'), progress)
        for src, n in (disk.CFG, 'images.json'), (ASBUILT, 'asbuilt.json'):
            if os.path.exists(src): shutil.copyfile(src, os.path.join(part, n))
        f = features.running()
        put_json(os.path.join(part, 'info.json'), {
            'name': name, 'time': int(time.time()), 'base': base_id(), 'firmware': text(path('fw', 'firmware.txt')),
            'patches': text(path('emmc.qcow2.patches')), 'maps': bool(disk.maps_parts()), 'images_gib': disk.size_gib()[0],
            'features': {k: f[k] for k in KEPT}})
        os.rename(part, os.path.join(DIR, sid))
    except BaseException: shutil.rmtree(part, ignore_errors=True); raise
    return sid

def check_restore(sid):
    """raises Problem if this snapshot does not fit what is in out/ now"""
    d, i = folder(sid), info(sid)
    if i['base'] != base_id():
        raise Problem('This snapshot belongs to another firmware image' + (f' ({i["firmware"]})' if i.get('firmware') else '') +
                      ' than the one synemu3 is set up with now.')
    if i['maps'] and not disk.maps_parts(): raise Problem('This snapshot was taken with maps. Add the maps again first.')
    c = {}
    if os.path.exists(os.path.join(d, 'images.json')):
        with open(os.path.join(d, 'images.json')) as f: c = json.load(f)
    if c.get('gib') and maps_end() > disk.region(c['gib'])[0]:
        raise Problem(f'The maps leave no room for the {c["gib"]} GB /fs/images of this snapshot.')
    room(os.path.getsize(os.path.join(d, 'state.qcow2')))

def restore(sid, progress=None):
    """put the snapshot in place of the unit's state (unit off). If anything fails, the unit stays as it was."""
    check_restore(sid)
    d, i = folder(sid), info(sid)
    state, new = path('state.qcow2'), path('state.qcow2.new')
    try: copy(os.path.join(d, 'state.qcow2'), new, progress)
    except BaseException:
        if os.path.exists(new): os.remove(new)
        raise
    pairs = [(state, new), (disk.CFG, os.path.join(d, 'images.json')), (ASBUILT, os.path.join(d, 'asbuilt.json'))]
    old = []
    try:
        for dst, src in pairs:
            if dst == ASBUILT and not os.path.exists(src): continue
            if os.path.exists(dst): os.replace(dst, dst + '.old')
            old.append(dst)
            if src == new: os.replace(new, dst)
            elif os.path.exists(src): shutil.copyfile(src, dst)
        if disk.maps_parts(): emmc_grow.attach()
        else: run(tool('qemu-img'), 'rebase', '-u', '-b', os.path.abspath(emmc_grow.BASE), '-F', 'qcow2', state)
        os.utime(state)                                       # run.py drops a state that is older than its base
    except BaseException:
        for dst in old:
            if os.path.exists(dst + '.old'): os.replace(dst + '.old', dst)
            elif os.path.exists(dst): os.remove(dst)
        if os.path.exists(new): os.remove(new)
        raise
    for p in [dst + '.old' for dst in old] + [path('state.new')]:
        if os.path.exists(p): os.remove(p)
    stamp = path('emmc.qcow2.patches')
    if i.get('patches') != text(stamp) and os.path.exists(stamp): os.remove(stamp)      # run.py: emmc_patch.py --update
    features.save(**i.get('features', {}))

def rename(sid, name):
    i = info(sid); i['name'] = clean_name(name); put_json(os.path.join(folder(sid), 'info.json'), i)

def delete(sid): shutil.rmtree(folder(sid))

def entries():
    """newest first"""
    out = []
    for sid in sorted(os.listdir(DIR) if os.path.isdir(DIR) else [], reverse=True):
        try:
            i = info(sid)
            out.append({'id': sid, 'size': os.path.getsize(os.path.join(DIR, sid, 'state.qcow2')),
                        **{k: i.get(k) for k in ('name', 'time', 'firmware', 'maps', 'images_gib', 'features')}})
        except (Problem, OSError, ValueError): pass
    return out


def main(a):
    if a[:1] == ['list'] and len(a) == 1:
        for s in entries(): print(f'{s["id"]}  {s["size"] / 1e9:5.2f} GB  {s["name"]}')
    elif a[:1] in (['save'], ['restore']) and len(a) == 2:
        if unit_running(): raise Problem('The unit is running: stop it first.')
        if a[0] == 'save': print(save(a[1]))
        else: restore(a[1]); print('restored; start the unit')
    elif a[:1] == ['rename'] and len(a) == 3: rename(a[1], a[2])
    elif a[:1] == ['delete'] and len(a) == 2: delete(a[1])
    else: sys.exit(__doc__.rsplit('\n\n', 1)[1].strip())

if __name__ == '__main__':
    try: main(sys.argv[1:])
    except Problem as e: sys.exit(str(e))

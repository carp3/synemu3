#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Grow the virtual eMMC to 64 GiB and add the Nav map / nav-voice images from Ford IVSU packages (*.TAR.GZ).

Disk chain:  ford-emmc.raw (never written) <- out/emmc.qcow2 (emmc_patch.py) <- out/maps.qcow2 (this tool, 64 GiB)
             <- out/state.qcow2 (run.py: persistent unit state). A factory reset (delete state.qcow2) keeps the maps.

On a real unit the packages' map_*.img / voice_nav_*.img (each a complete QNX6 filesystem image) are copied into
/fs/images and mounted by /etc/mount_all_images.sh (maps on /fs/sd/MAP, nav voice on /fs/Nuance). Copying 41 GB
through the emulated SD controller runs at ~1.3 MB/s (9 h), so instead every image becomes its own logical partition
in an MBR extended partition after the stock three (t177 /fs/mp, t180 /fs/images, t181 /fs/rwdata, which stay
untouched): maps are type 183 (/dev/hd0t183, hd0t183.1, ...), nav voice type 184. The guest mounts them read-only
like the image files (see build_ifs.py / README "Nav maps").

The unit's own state is kept: attach() puts out/state.qcow2 on top of the new layer and moves the unit's parameter
storage (DPS, the last MiB of the disk) to the new end of the disk.

setup_navigation.py asks for everything and calls this; directly:
    python3 tools/emmc_grow.py build DIR   # DIR = folder with the map packages; the emulator must be stopped
Host side is plain Python + qemu-img/qemu-io (portable)."""
import json, os, re, shutil, struct, subprocess, sys, tarfile, tempfile, time, zipfile, zlib

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); OUT = os.path.join(HERE, 'out')
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__))); import qimg
BASE, MAPS, STATE = (os.path.join(OUT, f) for f in ('emmc.qcow2', 'maps.qcow2', 'state.qcow2'))
LAYOUT = os.path.join(OUT, 'maps_layout.json')
LICENCE = os.path.join(HERE, 'config', 'maps_licence.txt')
GiB, MiB, SECT = 1 << 30, 1 << 20, 512
EXT_START, DISK = 4 * GiB, 64 * GiB
TYPES = {'map_': 183, 'voice_nav_': 184}
LICENCE_FROM_END = 0xFD200        # where APP_SUM (IVSU_Install_License) keeps the licence text in the DPS
PART = r'[A-Z0-9]{3,6}-[A-Z0-9]{4,8}-[A-Z0-9]{1,5}'


class Problem(Exception):
    """something the user can fix; the text says what"""


def tool(n): p = os.path.join(HERE, 'bin', n + ('.exe' if os.name == 'nt' else '')); return p if os.path.exists(p) else n
def run(*cmd, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    if r.returncode: raise Problem(f'{os.path.basename(cmd[0])} failed: {(r.stderr or r.stdout).strip()}')
    return r.stdout
def write(img, off, data):
    try: qimg.write(img, off, data)     # not qemu-io write -s: it reads its file in text mode on Windows (qimg.py)
    except OSError as e: raise Problem(f'writing {os.path.basename(img)} failed: {e}')
def read(img, off, n):
    """n bytes (a multiple of 512) at off, through the whole disk chain"""
    spec = json.dumps({'driver': 'raw', 'offset': off, 'size': n,
                       'file': {'driver': 'qcow2', 'file': {'driver': 'file', 'filename': os.path.abspath(img)}}})
    fd, name = tempfile.mkstemp(dir=OUT, prefix='tmp-'); os.close(fd)
    try:
        run(tool('qemu-img'), 'convert', '-O', 'raw', 'json:' + spec, name)
        with open(name, 'rb') as f: return f.read()
    finally: os.unlink(name)
def size_of(img): return json.loads(run(tool('qemu-img'), 'info', '--output=json', img))['virtual-size']
def entry(ptype, start, length):          # CHS fields unused (LBA), as fdisk writes for big disks
    return bytes([0, 0xfe, 0xff, 0xff, ptype, 0xfe, 0xff, 0xff]) + struct.pack('<II', start // SECT, length // SECT)
def boot_sector(entries):
    s = bytearray(SECT)
    for i, e in enumerate(entries): s[446 + 16 * i:462 + 16 * i] = e
    s[510:512] = b'\x55\xaa'; return bytes(s)

def images(folder):
    """[(name, package, member, size)] for every map_/voice_nav_ image in the package folder. Reads every package to
    its end, so a package that was not downloaded completely is found before anything is changed."""
    out = []
    pk = sorted(f for f in os.listdir(folder) if f.upper().endswith(('.TAR.GZ', '.TGZ')) and not f.startswith('.'))
    for i, f in enumerate(pk):
        print(f'  checking {i + 1}/{len(pk)}: {f}', flush=True)
        try:
            with tarfile.open(os.path.join(folder, f)) as t:
                for m in t:
                    name = os.path.basename(m.name)
                    if m.isfile() and name.endswith('.img') and name.startswith(tuple(TYPES)):
                        head = t.extractfile(m).read(0x2004)         # each image is a QNX6 filesystem: superblock at 8 KiB
                        if head[0x2000:] != b'\x22\x11\x19\x68': raise Problem(f'{f}: {name} is not a map image this unit can read')
                        out.append((name.replace('_new.img', '.img'), os.path.join(folder, f), m.name, m.size))
        except (tarfile.TarError, EOFError, OSError, zlib.error) as e:
            raise Problem(f'{f} is damaged or incomplete ({e}). Download it again.')
    seen = {}
    for x in out:
        if x[0] in seen: raise Problem(f'{x[0]} is in two packages: {os.path.basename(seen[x[0]])} and {os.path.basename(x[1])}. Keep one.')
        seen[x[0]] = x[1]
    return sorted(out, key=lambda x: (x[0].startswith('voice'), x[0]))

def build(imgs):
    # layout: per image one EBR (1 MiB slot) followed by the data, 1 MiB aligned
    plan, off = [], EXT_START
    for name, pkg, member, size in imgs:
        plan.append({'name': name, 'type': next(v for k, v in TYPES.items() if name.startswith(k)), 'ebr': off,
                     'off': off + MiB, 'size': size, 'pkg': os.path.basename(pkg)})
        off += MiB + ((size + MiB - 1) & ~(MiB - 1))
    import disk
    if off > disk.limit():
        raise Problem(f'the maps need {off / GiB:.1f} GiB; the unit\'s disk has 64 GiB' +
                      (f', {disk.config()["gib"]} GB of it for /fs/images' if disk.config().get('gib') else ''))
    new = MAPS + '.new'                                                       # the old maps stay until this one is complete
    if os.path.exists(new): os.unlink(new)
    need = sum(x[3] for x in imgs) + GiB
    free = shutil.disk_usage(OUT).free
    if free < need: raise Problem(f'not enough disk space: {need / GiB:.1f} GB needed, {free / GiB:.1f} GB free')
    try:
        run(tool('qemu-img'), 'create', '-q', '-f', 'qcow2', '-b', os.path.abspath(BASE), '-F', 'qcow2', new, '64G')
        mbr = bytearray(read(new, 0, SECT))
        mbr[446 + 48:462 + 48] = entry(0x05, EXT_START, DISK - EXT_START)    # slot 4: extended partition
        write(new, 0, bytes(mbr))
        for i, p in enumerate(plan):                                          # EBR chain (offsets: own EBR / ext start)
            e = [entry(p['type'], MiB, p['size'])]
            if i + 1 < len(plan): e.append(entry(0x05, plan[i + 1]['ebr'] - EXT_START, plan[i + 1]['off'] + plan[i + 1]['size'] - plan[i + 1]['ebr']))
            write(new, p['ebr'], boot_sector(e))
        for p, (name, pkg, member, size) in zip(plan, imgs):
            t0 = time.time()
            with tarfile.open(pkg) as t:
                src = t.extractfile(member); done = 0
                while True:
                    b = src.read(256 * MiB)
                    if not b: break
                    write(new, p['off'] + done, b); done += len(b)
                    print(f'\r  {name}: {done // MiB}/{size // MiB} MiB', end='', flush=True)
            print(f'  ({time.time() - t0:.0f} s)')
        os.replace(new, MAPS)
    finally:
        if os.path.exists(new): os.unlink(new)
    with open(LAYOUT, 'w') as f: json.dump({'about': 'logical partitions of out/maps.qcow2 (emmc_grow.py)', 'parts': plan}, f, indent=1)

def attach():
    """put the unit's state on top of the maps layer, keeping it (run.py would start anew otherwise)"""
    if not os.path.exists(STATE): return False
    size = size_of(STATE); dps = read(STATE, size - MiB, MiB) if size != DISK else None
    # grow first: grown on top of the larger maps layer, qemu-img would fill the new part with zeros and hide the maps
    if dps is not None: run(tool('qemu-img'), 'resize', '-q', STATE, str(DISK))
    run(tool('qemu-img'), 'rebase', '-u', '-b', os.path.abspath(MAPS), '-F', 'qcow2', STATE)
    if dps is not None: write(STATE, DISK - MiB, dps)
    mbr = read(MAPS, 0, SECT)
    if read(STATE, 0, SECT) != mbr: write(STATE, 0, mbr)
    import disk; disk.relayout(STATE)                                         # a larger /fs/images (tools/disk.py)
    with open(LAYOUT) as f: first = json.load(f)['parts'][0]
    if read(STATE, first['off'] + 0x2000, SECT)[:4] != b'\x22\x11\x19\x68': raise Problem('the maps are not visible to the unit (bug in emmc_grow.py)')
    os.utime(STATE)                                                           # newer than its base (run.py checks)
    return True

def find_licence(path):
    """licence text from a .txt file, or from the licence package (.tar.gz / .zip) that holds one; None if there is none"""
    def good(b):
        t = b.decode('latin1').strip('\0\r\n\t ,')
        return t if len(b) <= 4096 and re.fullmatch(rf'{PART}(\s*,\s*{PART})*', t) else None
    def named(n): n = os.path.basename(n).lower(); return n.endswith('.txt') and 'licen' in n
    low = path.lower()
    try:
        if low.endswith(('.tar.gz', '.tgz', '.tar')):
            with tarfile.open(path) as t:
                for m in t:
                    if m.isfile() and named(m.name) and good(t.extractfile(m).read(8192)): return good(t.extractfile(m).read(8192))
        elif low.endswith('.zip'):
            with zipfile.ZipFile(path) as z:
                for n in z.namelist():
                    if named(n) and good(z.read(n)): return good(z.read(n))
        elif os.path.getsize(path) <= 4096:
            with open(path, 'rb') as f: return good(f.read())
    except (OSError, EOFError, tarfile.TarError, zipfile.BadZipFile, zlib.error): pass
    return None

def seed_licence(state):
    """write config/maps_licence.txt where the unit's own installer keeps it (QEMU stopped)"""
    if not os.path.exists(LICENCE): return False
    with open(LICENCE, 'rb') as f: text = f.read().strip()
    off = size_of(state) - LICENCE_FROM_END
    old = read(state, off, 4096); n = old.find(b'\0')
    if old[:n if n >= 0 else 4096] == text: return False
    blk = bytearray(old); end = max(len(text) + 1, (n if n >= 0 else 0))
    blk[:end] = text.ljust(end, b'\0')
    write(state, off, bytes(blk)); return True

if __name__ == '__main__':
    if len(sys.argv) != 3 or sys.argv[1] != 'build': sys.exit(__doc__)
    try:
        found = images(sys.argv[2])
        if not found: sys.exit(f'no map or voice images in {sys.argv[2]}')
        build(found); attach()
    except Problem as e: sys.exit(str(e))

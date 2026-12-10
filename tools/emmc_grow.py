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

    python3 tools/emmc_grow.py build DIR   # DIR = folder with the map packages; the emulator must be stopped
Host side is plain Python + qemu-img/qemu-io (portable)."""
import json, os, struct, subprocess, sys, tarfile, tempfile, time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__))); OUT = os.path.join(HERE, 'out')
BASE, MAPS = os.path.join(OUT, 'emmc.qcow2'), os.path.join(OUT, 'maps.qcow2')
LAYOUT = os.path.join(OUT, 'maps_layout.json')
PKGS = sys.argv[2] if len(sys.argv) > 2 else os.environ.get('SYNC3_MAPS', '')
GiB, MiB, SECT = 1 << 30, 1 << 20, 512
EXT_START, DISK = 4 * GiB, 64 * GiB
TYPES = {'map_': 183, 'voice_nav_': 184}

def tool(n): p = os.path.join(HERE, 'bin', n + ('.exe' if os.name == 'nt' else '')); return p if os.path.exists(p) else n
def write(img, off, data):
    with tempfile.NamedTemporaryFile(delete=False) as t: t.write(data)
    try: subprocess.run([tool('qemu-io'), '-f', 'qcow2', '-c', f'write -s {t.name} {off} {len(data)}', img], check=True, capture_output=True)
    finally: os.unlink(t.name)
def read(img, off, n):
    with tempfile.NamedTemporaryFile(delete=False) as t: name = t.name
    try:
        subprocess.run([tool('qemu-img'), 'dd', '-f', 'qcow2', '-O', 'raw', f'if={img}', f'of={name}', 'bs=512',
                        f'skip={off // SECT}', f'count={(n + SECT - 1) // SECT}'], check=True, capture_output=True)
        return open(name, 'rb').read()[:n]
    finally: os.unlink(name)
def entry(ptype, start, length):          # CHS fields unused (LBA), as fdisk writes for big disks
    return bytes([0, 0xfe, 0xff, 0xff, ptype, 0xfe, 0xff, 0xff]) + struct.pack('<II', start // SECT, length // SECT)
def boot_sector(entries):
    s = bytearray(SECT)
    for i, e in enumerate(entries): s[446 + 16 * i:462 + 16 * i] = e
    s[510:512] = b'\x55\xaa'; return bytes(s)

def images():
    """[(name, package, member, size)] for every map_/voice_nav_ image in the package folder, largest first"""
    out = []
    if not os.path.isdir(PKGS): sys.exit('usage: emmc_grow.py build DIR   (DIR = folder with the map *.tar.gz packages)')
    for f in sorted(os.listdir(PKGS)):
        if not f.upper().endswith('.TAR.GZ'): continue
        with tarfile.open(os.path.join(PKGS, f)) as t:
            for m in t.getmembers():
                if m.name.endswith('.img') and m.name.startswith(tuple(TYPES)):
                    out.append((m.name.replace('_new.img', '.img'), os.path.join(PKGS, f), m.name, m.size))
    return sorted(out, key=lambda x: (x[0].startswith('voice'), x[0]))

def build():
    imgs = images()
    if not imgs: sys.exit(f'no map/voice images in {PKGS}')
    # layout: per image one EBR (1 MiB slot) followed by the data, 1 MiB aligned
    plan, off = [], EXT_START
    for name, pkg, member, size in imgs:
        plan.append({'name': name, 'type': next(v for k, v in TYPES.items() if name.startswith(k)), 'ebr': off,
                     'off': off + MiB, 'size': size, 'pkg': os.path.basename(pkg)})
        off += MiB + ((size + MiB - 1) & ~(MiB - 1))
    if off > DISK: sys.exit(f'needs {off / GiB:.1f} GiB > 64 GiB')
    if os.path.exists(MAPS): os.unlink(MAPS)
    subprocess.run([tool('qemu-img'), 'create', '-q', '-f', 'qcow2', '-b', os.path.abspath(BASE), '-F', 'qcow2', MAPS, '64G'], check=True)
    mbr = bytearray(read(MAPS, 0, SECT))
    mbr[446 + 48:462 + 48] = entry(0x05, EXT_START, DISK - EXT_START)        # slot 4: extended partition
    write(MAPS, 0, bytes(mbr))
    for i, p in enumerate(plan):                                              # EBR chain (offsets: own EBR / ext start)
        e = [entry(p['type'], MiB, p['size'])]
        if i + 1 < len(plan): e.append(entry(0x05, plan[i + 1]['ebr'] - EXT_START, plan[i + 1]['off'] + plan[i + 1]['size'] - plan[i + 1]['ebr']))
        write(MAPS, p['ebr'], boot_sector(e))
    for p, (name, pkg, member, size) in zip(plan, imgs):
        t0 = time.time()
        with tarfile.open(pkg) as t:
            src = t.extractfile(member); done = 0
            while True:
                b = src.read(256 * MiB)
                if not b: break
                write(MAPS, p['off'] + done, b); done += len(b)
                print(f'\r{name}: {done // MiB}/{size // MiB} MiB', end='', flush=True)
        print(f'  ({time.time() - t0:.0f} s)')
    json.dump({'about': 'logical partitions of out/maps.qcow2 (emmc_grow.py)', 'parts': plan}, open(LAYOUT, 'w'), indent=1)
    print(f'maps.qcow2: {len(plan)} images, {off / GiB:.1f} GiB used')

if __name__ == '__main__':
    {'build': build}.get(sys.argv[1] if len(sys.argv) > 1 else '', lambda: print(__doc__))()

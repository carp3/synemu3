#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Room for apps and mods: a larger /fs/images.

The stock eMMC (4 GiB) gives /fs/images 1 GiB, and FMods Tools alone fills it (its apps keep their data in
/fs/images/fmods_apps_data). The unit mounts /dev/hd0t180 on /fs/images from its boot image, so a larger /fs/images
is a larger partition of MBR type 180 elsewhere on the disk, with the stock one retired (type RETIRED). It sits at the
end of the 64 GiB disk that tools/emmc_grow.py uses for the maps (out of their way; the last MiB keeps the unit's
parameter storage, DPS), as a logical partition in the same extended partition:
    MBR slot 4: extended, 4 GiB .. 64 GiB. EBR chain: the map partitions (if any), then this one.
Only out/state.qcow2 is written (MBR, our EBR, the link from the last map EBR, the new filesystem), and every sector
this tool writes outside its own partition is listed in out/images.json, so it can be put back when the maps change
(emmc_grow.attach calls relayout).

A new unit gets the larger partition before its first start, empty (run.py, size from config/features.json
"images_gb"). A unit in use keeps its files: stage() adds the new partition as type STAGE, the running unit copies
/fs/images onto it (copy_commands, through the shell), then switch() swaps the types. web/server.py runs these steps.
QEMU must be stopped for stage, switch and new_unit. Host side: Python standard library plus qemu-img / qemu-io."""
import json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import emmc_grow, qnx6
from emmc_grow import MiB, GiB, SECT, DISK, EXT_START, Problem, read, write, size_of, entry, boot_sector, run, tool

OUT = emmc_grow.OUT; STATE = emmc_grow.STATE; MAPS = emmc_grow.MAPS; BASE = emmc_grow.BASE
CFG = os.path.join(OUT, 'images.json')
IMAGES, STAGE, RETIRED = 180, 186, 0x7f       # /fs/images; new one while it is filled; the stock one afterwards
STOCK = 1                                       # GiB: the stock partition (1008 MiB)
SIZES = (4, 8, 16)                              # GiB offered
MOUNT = '/fs/images_new'                        # where the unit mounts the new partition to fill it


def config():
    try:
        with open(CFG) as f: return json.load(f)
    except (OSError, ValueError): return {}

def save(c):
    with open(CFG + '.tmp', 'w') as f: json.dump(c, f, indent=1)
    os.replace(CFG + '.tmp', CFG)

def size_gib():
    """/fs/images now: GiB (1 = stock), and whether a copy is half done"""
    c = config()
    return (c['gib'] if c.get('state') == 'done' else STOCK), c.get('state') == 'stage'

def region(gib):
    """(EBR offset, partition offset, size) at the end of the disk, before the DPS (last MiB)"""
    size = gib * GiB
    return DISK - MiB - size - MiB, DISK - MiB - size, size

def maps_parts():
    if not (os.path.exists(MAPS) and os.path.exists(emmc_grow.LAYOUT)): return []
    with open(emmc_grow.LAYOUT) as f: return json.load(f)['parts']

def limit():
    """where the maps must end (emmc_grow.build): before our partition"""
    c = config()
    return region(c['gib'])[0] if c.get('gib') else DISK - MiB

def to_64(state):
    """a state that sits on the 4 GiB eMMC: grow it to 64 GiB and move the DPS (last MiB) to the new end"""
    size = size_of(state)
    if size == DISK: return
    dps = read(state, size - MiB, MiB)
    run(tool('qemu-img'), 'resize', '-q', state, str(DISK))
    write(state, DISK - MiB, dps)

def base_of(state):
    return MAPS if maps_parts() else BASE

def read_base(state, off):
    """a sector as the layers below the state have it (zeros past their end)"""
    b = base_of(state)
    return read(b, off, SECT) if off + SECT <= size_of(b) else bytes(SECT)

def relayout(state=STATE):
    """write the partition table for out/images.json into the state: MBR (extended partition, type of the stock
    /fs/images), our EBR, the link to it. Sectors written before and not needed now are put back as below."""
    c = config()
    if not c.get('gib'): return
    ebr, off, size = region(c['gib'])
    want = {}
    mbr = bytearray(read_base(state, 0))
    for i in range(4):                                       # the stock /fs/images
        e = 446 + 16 * i
        if mbr[e + 4] in (IMAGES, RETIRED) and i < 3: mbr[e + 4] = RETIRED if c['state'] == 'done' else IMAGES
    mbr[446 + 48:462 + 48] = entry(0x05, EXT_START, DISK - EXT_START)
    want[0] = bytes(mbr)
    ptype = IMAGES if c['state'] == 'done' else STAGE
    parts = maps_parts()
    if parts:                                                # last map EBR: add the link to ours (slot 2)
        last = parts[-1]['ebr']
        b = bytearray(read_base(state, last))
        b[446 + 16:462 + 16] = entry(0x05, ebr - EXT_START, size + MiB)
        want[last] = bytes(b)
        want[ebr] = boot_sector([entry(ptype, MiB, size)])
    else:                                                    # the first EBR is at the start of the extended partition
        want[EXT_START] = boot_sector([entry(ptype, off - EXT_START, size)])
    for o in c.get('written', []):
        if o not in want: write(state, o, read_base(state, o))
    for o, d in want.items():
        if read(state, o, SECT) != d: write(state, o, d)
    c['written'] = sorted(want); save(c)

class _Rec:
    """file stand-in for qnx6.make: collects the writes"""
    def __init__(self): self.at = 0; self.w = []
    def seek(self, p, whence=0): self.at = p
    def write(self, d): self.w.append((self.at, bytes(d))); self.at += len(d); return len(d)

def format_part(state, gib):
    """an empty QNX6 filesystem in our region (whatever was there before reads as zeros first)"""
    ebr, off, size = region(gib)
    cmds = []
    for o in range(ebr, off + size, GiB):                    # qemu-io takes at most 2 GiB per write; one call for all
        cmds += ['-c', f'write -z {o} {min(GiB, off + size - o)}']
    run(tool('qemu-io'), '-f', 'qcow2', *cmds, os.path.abspath(state))
    r = _Rec(); qnx6.make(r, off, size)
    runs = []                                                # join neighbouring writes: one qemu-io call each
    for p, d in sorted(r.w):
        if runs and runs[-1][0] + len(runs[-1][1]) == p: runs[-1][1] += d
        else: runs.append([p, bytearray(d)])
    for p, d in runs: write(state, p, bytes(d))

def check_room(gib):
    if gib not in SIZES: raise Problem(f'choose one of {", ".join(map(str, SIZES))} GB')
    parts = maps_parts()
    if parts and parts[-1]['off'] + parts[-1]['size'] > region(gib)[0]:
        raise Problem(f'the maps leave no room for {gib} GB; choose less')

def new_unit(gib, state=STATE):
    """a new unit (not started yet): /fs/images starts on the larger partition"""
    if not gib or gib <= STOCK: return False
    check_room(gib); to_64(state)
    save({'gib': gib, 'state': 'done'})
    format_part(state, gib); relayout(state); return True

def stage(gib, state=STATE):
    """a unit in use: add the larger partition, empty, as STAGE (QEMU stopped). The unit copies onto it next."""
    now, _ = size_gib()
    if now != STOCK: raise Problem(f'/fs/images already has {now} GB')    # one grow, from the stock partition
    check_room(gib); to_64(state)
    c = config(); c.update(gib=gib, state='stage'); save(c)
    format_part(state, gib); relayout(state)

def copy_commands():
    """shell commands for the running unit: fill the new partition from /fs/images; the last line prints @COPIED"""
    # a loopback disk served from a file in /fs/images keeps it open, and cp can't read it (FMods' virtual_usb.img on
    # /fs/usb8): end those drivers first; the unit restarts after the copy anyway
    free = ('for p in $(pidin -F "%a %A" | grep "[l]oopback.*fd=/fs/images/" | sed "s/^ *//; s/ .*//"); do kill $p; done; '
            'sleep 2')
    return [free, f'mount -t qnx6 -o noatime /dev/hd0t{STAGE} {MOUNT} && echo @MOUNTED',
            f'cd /fs/images && for f in * .[!.]*; do [ -e "$f" ] && [ "$f" != .boot ] && cp -Rp "$f" {MOUNT}/; done; cd /',
            f'a=$(find /fs/images | wc -l); b=$(find {MOUNT} | wc -l); echo "@FILES $a $b"',
            f'sync; umount {MOUNT}; echo @COPIED']

def switch(state=STATE):
    """after the copy (QEMU stopped): the new partition becomes /fs/images, the stock one is retired"""
    c = config()
    if c.get('state') != 'stage': raise Problem('nothing to switch')
    c['state'] = 'done'; save(c); relayout(state)

def cancel(state=STATE):
    """forget a half-done grow: the stock /fs/images stays (QEMU stopped)"""
    if config().get('state') == 'stage': forget(state)

def forget(state=None):
    """back to the stock table (state given: put every sector back), or a new unit (out/images.json goes)"""
    if state:
        for o in config().get('written', []): write(state, o, read_base(state, o))
    try: os.remove(CFG)
    except OSError: pass


if __name__ == '__main__':
    a = sys.argv[1:]
    try:
        if a[:1] == ['size']: print('%d GB%s' % ((g := size_gib())[0], ' (copy not finished)' if g[1] else ''))
        else: sys.exit('usage: disk.py size   (to change it: the Features page of the web interface)')
    except Problem as e: sys.exit(str(e))

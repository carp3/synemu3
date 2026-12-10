#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build a USB flash drive image from a zip file: MBR with one FAT32 partition holding the zip's folders and files
(long file names included). Python standard library only.

    python3 tools/usbdisk.py ARCHIVE.zip OUT.img [LABEL]

The image is a sparse raw file, at least 272 MiB (FAT32 needs 65525 clusters of 4 KiB) and about 1.25x the
unpacked size. The web interface plugs it into the running unit (see web/server.py, usb_insert)."""
import os, struct, sys, time, zipfile

SECTOR = 512
CLUSTER = 4096
SPC = CLUSTER // SECTOR                 # sectors per cluster
PART_START = 2048                       # first partition sector (1 MiB alignment, as on a formatted stick)
RESERVED = 32                           # reserved sectors (boot sector, FSInfo at 1, backup boot sector at 6)
MIN_SIZE = 272 << 20                   # 65525+ clusters of 4 KiB after the FATs
EOC = 0x0FFFFFFF


class Node:
    def __init__(self, name, is_dir, info=None):
        self.name, self.is_dir, self.info = name, is_dir, info
        self.children = {}              # lower-case name -> Node
        self.cluster = 0
        self.size = info.file_size if info else 0


def tree(zf):
    root = Node('', True)
    for info in zf.infolist():
        parts = [p for p in info.filename.replace('\\', '/').split('/') if p not in ('', '.')]
        if not parts or '..' in parts or parts[0] == '__MACOSX' or parts[-1] == '.DS_Store':
            continue
        node = root
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            is_dir = not last or info.is_dir()
            child = node.children.get(part.lower())
            if child is None:
                child = node.children[part.lower()] = Node(part, is_dir, None if is_dir else info)
            if not child.is_dir:
                if not last:
                    raise ValueError(f'{info.filename}: a file and a folder have the same name')
                child.info, child.size = info, info.file_size
            node = child
    return root


SHORT_OK = set('ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789$%\'-_@~`!(){}^#&')


def short_name(name, taken):
    """8.3 name for name, unique in taken (a set of 11-byte names). Returns (11 bytes, needs a long name)."""
    up = name.upper()
    base, dot, ext = up.rpartition('.') if '.' in up.lstrip('.') else (up, '', '')
    clean = lambda s: ''.join(c if c in SHORT_OK else '_' for c in s.replace(' ', '').replace('.', ''))
    b, e = clean(base), clean(ext)[:3]
    exact = (name == up and b == base and e == ext and 0 < len(b) <= 8 and len(ext) <= 3)
    if exact:
        sn = (b.ljust(8) + e.ljust(3)).encode('ascii')
        if sn not in taken:
            taken.add(sn); return sn, False
    for n in range(1, 1000000):
        tail = f'~{n}'
        sn = ((b or '_')[:8 - len(tail)] + tail).ljust(8) + e.ljust(3)
        sn = sn.encode('ascii')
        if sn not in taken:
            taken.add(sn); return sn, True
    raise ValueError('too many similar names')


def lfn_checksum(sn):
    s = 0
    for c in sn:
        s = (((s & 1) << 7) + (s >> 1) + c) & 0xff
    return s


def lfn_entries(name, sn):
    u = name.encode('utf-16-le')
    chars = [u[i:i + 2] for i in range(0, len(u), 2)]
    if len(chars) > 255:
        raise ValueError(f'{name}: name longer than 255 characters')
    if len(chars) % 13:
        chars += [b'\0\0'] + [b'\xff\xff'] * (12 - len(chars) % 13)
    chk = lfn_checksum(sn)
    out = []
    for i in range(len(chars) // 13):
        c = chars[i * 13:(i + 1) * 13]
        seq = i + 1 | (0x40 if i == len(chars) // 13 - 1 else 0)
        out.append(bytes([seq]) + b''.join(c[0:5]) + bytes([0x0f, 0, chk]) + b''.join(c[5:11]) + b'\0\0' + b''.join(c[11:13]))
    return out[::-1]


def dos_time(dt):
    y, mo, d, h, mi, s = dt
    return ((max(y, 1980) - 1980) << 9 | mo << 5 | d), (h << 11 | mi << 5 | s // 2)


def entry(sn, attr, cluster, size, dt):
    date, tm = dos_time(dt)
    return struct.pack('<11sBBBHHHHHHHI', sn, attr, 0, 0, tm, date, date, cluster >> 16, tm, date, cluster & 0xffff, size)


def dir_entries(node, parent_cluster, now):
    """Directory contents as bytes (without padding)."""
    taken, out = set(), []
    if parent_cluster is not None:                      # not the root folder
        out.append(entry(b'.          ', 0x10, node.cluster, 0, now))
        out.append(entry(b'..         ', 0x10, parent_cluster, 0, now))
    for child in sorted(node.children.values(), key=lambda n: n.name.lower()):
        sn, long = short_name(child.name, taken)
        if long:
            out += lfn_entries(child.name, sn)
        dt = child.info.date_time if child.info else now
        out.append(entry(sn, 0x10 if child.is_dir else 0x20, child.cluster if child.size or child.is_dir else 0,
                         0 if child.is_dir else child.size, dt))
    return out


def clusters_for(nbytes):
    return max(1, -(-nbytes // CLUSTER))


def build(zip_path, out_path, label='SYNCUSB'):
    zf = zipfile.ZipFile(zip_path)
    root = tree(zf)
    now = time.localtime()[:6]

    # Directory sizes depend only on names, so lay out clusters before writing anything.
    dirs, files = [], []
    def walk(node):
        (dirs if node.is_dir else files).append(node)
        for c in node.children.values():
            walk(c)
    walk(root)
    def dir_bytes(node):
        n = len(node.children) + 2
        n += sum(len(lfn_entries(c.name, b'X' * 11)) for c in node.children.values())  # upper bound
        return (n + 1) * 32
    total = sum(clusters_for(dir_bytes(d)) for d in dirs) + sum(clusters_for(f.size) for f in files if f.size)

    data_bytes = total * CLUSTER
    size = max(MIN_SIZE, (data_bytes * 5 // 4 + (16 << 20) + (1 << 20) - 1) // (1 << 20) << 20)
    part_sectors = size // SECTOR - PART_START
    # FAT size: solve fat_sectors so that the FAT covers every data cluster.
    fat_sectors = 1
    while True:
        data_sectors = part_sectors - RESERVED - 2 * fat_sectors
        count = data_sectors // SPC
        need = -(-(count + 2) * 4 // SECTOR)
        if need <= fat_sectors:
            break
        fat_sectors = need
    if count < 65525 or total > count:
        raise ValueError('internal: bad FAT32 geometry')

    nxt = 2
    for d in dirs:
        d.cluster, d.nclusters = nxt, clusters_for(dir_bytes(d)); nxt += d.nclusters
    for f in files:
        f.nclusters = clusters_for(f.size) if f.size else 0
        if f.nclusters:
            f.cluster = nxt; nxt += f.nclusters
    used = nxt - 2

    fat = bytearray((count + 2) * 4)
    struct.pack_into('<II', fat, 0, 0x0FFFFFF8, EOC)
    for n in dirs + files:
        for k in range(getattr(n, 'nclusters', 0)):
            struct.pack_into('<I', fat, (n.cluster + k) * 4, n.cluster + k + 1 if k < n.nclusters - 1 else EOC)

    part = PART_START * SECTOR
    fat0 = part + RESERVED * SECTOR
    data0 = fat0 + 2 * fat_sectors * SECTOR
    caddr = lambda c: data0 + (c - 2) * CLUSTER

    lab = ''.join(c if c in SHORT_OK or c == ' ' else '_' for c in label.upper())[:11].strip() or 'SYNCUSB'
    lab = lab.encode('ascii').ljust(11)
    serial = int(time.time()) & 0xffffffff
    boot = bytearray(SECTOR)
    boot[0:3] = b'\xeb\x58\x90'
    boot[3:11] = b'MSWIN4.1'
    struct.pack_into('<HBHBHHBHHHII', boot, 11, SECTOR, SPC, RESERVED, 2, 0, 0, 0xf8, 0, 63, 255, PART_START, part_sectors)
    struct.pack_into('<IHHIHH', boot, 36, fat_sectors, 0, 0, root.cluster, 1, 6)
    struct.pack_into('<BBBI11s8s', boot, 64, 0x80, 0, 0x29, serial, lab, b'FAT32   ')
    boot[510:512] = b'\x55\xaa'
    fsinfo = bytearray(SECTOR)
    struct.pack_into('<I', fsinfo, 0, 0x41615252)
    struct.pack_into('<III', fsinfo, 484, 0x61417272, count - used, nxt)
    struct.pack_into('<I', fsinfo, 508, 0xAA550000)

    mbr = bytearray(SECTOR)
    struct.pack_into('<B3sB3sII', mbr, 446, 0, b'\xfe\xff\xff', 0x0c, b'\xfe\xff\xff', PART_START, part_sectors)
    mbr[440:444] = struct.pack('<I', serial)
    mbr[510:512] = b'\x55\xaa'

    tmp = out_path + '.part'
    with open(tmp, 'wb') as out:
        out.truncate(size)
        out.seek(0); out.write(mbr)
        for base in (part, part + 6 * SECTOR):
            out.seek(base); out.write(boot); out.write(fsinfo)
            out.seek(base + 2 * SECTOR - 2); out.write(b'\x55\xaa')
        for k in range(2):
            out.seek(fat0 + k * fat_sectors * SECTOR); out.write(fat)
        parents = {id(root): None}
        for d in dirs:
            for c in d.children.values():
                parents[id(c)] = d
        for d in dirs:
            p = parents[id(d)]
            raw = b''.join(dir_entries(d, None if d is root else (0 if p is root else p.cluster), now))
            if d is root:                               # volume label entry first
                raw = entry(lab, 0x08, 0, 0, now) + raw
            out.seek(caddr(d.cluster)); out.write(raw)
        for f in files:
            if not f.nclusters:
                continue
            out.seek(caddr(f.cluster))
            with zf.open(f.info) as src:
                while True:
                    chunk = src.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
    os.replace(tmp, out_path)
    return {'files': len(files), 'folders': len(dirs) - 1, 'bytes': sum(f.size for f in files), 'image': size}


if __name__ == '__main__':
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    print(build(sys.argv[1], sys.argv[2], *sys.argv[3:4]))

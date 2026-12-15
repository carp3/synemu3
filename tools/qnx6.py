#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read files from, and create empty, QNX6 ("Power-Safe") filesystems.

Reading: Volume(file, offset) -> .lookup('NAV/libagnss.so'), .read(inode), .entries(inode), .extract(...).
Formatting: make(file, offset, size).

SYNC 3 keeps its writable data (/fs/images, /fs/rwdata) on two QNX6 partitions that the factory formats; the
firmware itself never runs mkqnx6fs. This tool creates such an empty filesystem so the emulated eMMC can be
built from the firmware update package alone.

Layout written (block size 1024, all numbers little endian):
  0x0000-0x2000  boot area (left zero; only x86 PCs boot from it)
  0x2000         superblock (512 bytes, CRC-32/BZIP2-style checksum over bytes 8..511)
  0x3000         block 0 .. nb-1
  end            backup superblock (copy of the first)
Blocks: bitmap indirect, bitmap, inode-table indirects, inode table; then the same amount reserved for the second
(snapshot) copy of the metadata, then the root directory and the .boot directory.
"""
import mmap, os, struct, sys, time

BS = 1024
PTRS = BS // 4
NONE = 0xffffffff


def crc32_be(data):
    c = 0
    for byte in data:
        c ^= byte << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) & 0xffffffff if c & 0x80000000 else (c << 1) & 0xffffffff
    return c


def _ptrblock(ptrs):
    return struct.pack('<%dI' % len(ptrs), *ptrs) + b'\xff' * (BS - 4 * len(ptrs))


def _root(size, ptrs, levels):
    ptrs = list(ptrs) + [NONE] * (16 - len(ptrs))
    return struct.pack('<Q16IBB6x', size, *ptrs, levels, 1)


def _dirent(ino, name):
    return struct.pack('<IB27s', ino, len(name), name)


def make(f, offset, size, volume_id=None, stamp=None):
    """Format size bytes of file f starting at offset."""
    stamp = int(time.time()) if stamp is None else stamp
    volume_id = os.urandom(16) if volume_id is None else volume_id
    nb = (size - 0x4000) // BS                  # 12 KiB before block 0, 4 KiB for the backup superblock
    ninodes = (nb // 8 + 1023) // 1024 * 1024   # as the factory images: one inode per 8 blocks, in units of 1024
    bm_bytes = (nb + 7) // 8
    bm_blocks = (bm_bytes + BS - 1) // BS
    it_blocks = ninodes * 128 // BS
    assert bm_blocks <= PTRS * PTRS and it_blocks <= 16 * PTRS * PTRS
    writes = {}

    # bitmap: up to 2 GiB one indirect level (block 0, then the bitmap data from block 1); larger filesystems two:
    # block 0 points to the second-level blocks, they to the data.
    if bm_blocks <= PTRS:
        bm_levels, bm_first = 1, 1
        writes[0] = _ptrblock(list(range(1, 1 + bm_blocks)))
    else:
        n_bl2 = (bm_blocks + PTRS - 1) // PTRS
        bm_levels, bm_first = 2, 1 + n_bl2
        writes[0] = _ptrblock(list(range(1, 1 + n_bl2)))
        for i in range(n_bl2):
            writes[1 + i] = _ptrblock(list(range(bm_first + i * PTRS, bm_first + min((i + 1) * PTRS, bm_blocks))))
    # inode table: level-2 tree. L2 indirects, then the L1 indirect, then the data.
    n_l2 = (it_blocks + PTRS - 1) // PTRS
    l2_first = bm_first + bm_blocks
    n_l1 = (n_l2 + PTRS - 1) // PTRS            # the superblock's root holds up to 16 of them (> 2 GiB: more than 1)
    l1 = l2_first + n_l2
    it_first = l1 + n_l1
    for i in range(n_l1):
        writes[l1 + i] = _ptrblock(list(range(l2_first + i * PTRS, l2_first + min((i + 1) * PTRS, n_l2))))
    for i in range(n_l2):
        data = list(range(it_first + i * PTRS, it_first + min((i + 1) * PTRS, it_blocks)))
        writes[l2_first + i] = _ptrblock(data)
    meta = it_first + it_blocks                 # metadata blocks of one copy
    root_blk, boot_blk = 2 * meta, 2 * meta + 1  # after the reserved second copy
    used = 2 * meta + 2

    def inode(mode, ext, blk):
        return struct.pack('<QIIIIIIHH', BS, 0, 0, stamp, stamp, stamp, stamp, mode, ext) + \
            struct.pack('<16I', blk, *[NONE] * 15) + bytes([0, 1]) + bytes(26)
    it0 = inode(0o40775, 3, root_blk) + inode(0o40700, 2, boot_blk)
    writes[it_first] = it0 + bytes(BS - len(it0))
    rd = _dirent(1, b'.') + _dirent(1, b'..') + _dirent(2, b'.boot')
    writes[root_blk] = rd + bytes(BS - len(rd))
    bd = _dirent(2, b'.') + _dirent(1, b'..')
    writes[boot_blk] = bd + bytes(BS - len(bd))

    bm = bytearray(bm_blocks * BS)
    for b in range(used):
        bm[b // 8] |= 1 << (b % 8)
    for b in range(nb, bm_blocks * BS * 8):     # bits past the end count as used
        bm[b // 8] |= 1 << (b % 8)
    for i in range(bm_blocks):
        chunk = bytes(bm[i * BS:(i + 1) * BS])
        if chunk.strip(b'\0'):
            writes[bm_first + i] = chunk

    sb = struct.pack('<IIQIIIHH16sIIIIII', 0x68191122, 0, 1, stamp, stamp, 0x100, 4, 3, volume_id, BS,
                     ninodes, ninodes - 2, nb, nb - used, 4)
    sb += _root(it_blocks * BS, list(range(l1, l1 + n_l1)), 2) + _root(bm_bytes, [0], bm_levels) + _root(0, [], 0) + _root(0, [], 0)
    sb += bytes(512 - len(sb))
    sb = sb[:4] + struct.pack('<I', crc32_be(sb[8:])) + sb[8:]

    f.seek(offset)
    f.write(bytes(0x3000))
    f.seek(offset + 0x2000)
    f.write(sb)
    for blk in sorted(writes):
        f.seek(offset + 0x3000 + blk * BS)
        f.write(writes[blk])
    f.seek(offset + 0x3000 + nb * BS)
    f.write(sb + bytes(0x1000 - 512))
    return nb


MAGIC = 0x68191122
S_IFMT, S_IFDIR, S_IFREG, S_IFLNK = 0o170000, 0o040000, 0o100000, 0o120000


class Volume:
    """Read-only view of a QNX6 filesystem that starts at byte `offset` of an open file."""

    def __init__(self, f, offset=0):
        self.map = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        self.offset = offset
        first = self._superblock(offset + 0x2000)
        if first is None:
            raise ValueError('no QNX6 superblock at %#x' % offset)
        self.bs, self.nb = first['bs'], first['nb']
        # The filesystem alternates between its two superblocks; the one with the higher serial is current.
        second = self._superblock(offset + 0x3000 + self.nb * self.bs)
        sb = max((x for x in (first, second) if x), key=lambda x: x['serial'])
        self.inode_blocks = self._map(*sb['inodes'])
        self.long_blocks = self._map(*sb['longnames'])

    def _superblock(self, pos):
        if pos + 512 > len(self.map) or struct.unpack_from('<I', self.map, pos)[0] != MAGIC:
            return None
        serial, = struct.unpack_from('<Q', self.map, pos + 8)
        bs, = struct.unpack_from('<I', self.map, pos + 48)
        nb, = struct.unpack_from('<I', self.map, pos + 60)
        roots = []
        for k in range(4):
            base = pos + 72 + 80 * k
            size, = struct.unpack_from('<Q', self.map, base)
            roots.append((size, struct.unpack_from('<16I', self.map, base + 8), self.map[base + 72]))
        return dict(serial=serial, bs=bs, nb=nb, inodes=roots[0], longnames=roots[2])

    def block(self, n):
        pos = self.offset + 0x3000 + n * self.bs
        return self.map[pos:pos + self.bs]

    def _map(self, size, pointers, levels):
        """Data block numbers of an object (None for a hole), in file order."""
        count = (size + self.bs - 1) // self.bs
        level = [p for p in pointers]
        for _ in range(levels):
            nxt = []
            for p in level:
                if len(nxt) >= count:
                    break
                if p == NONE:
                    nxt.append(NONE)          # hole: keeps the position, its subtree is all holes
                else:
                    nxt.extend(struct.unpack('<%dI' % (self.bs // 4), self.block(p)))
            level = nxt
        return [None if p == NONE else p for p in level[:count]]

    def stat(self, ino):
        """(size, mode, pointers, levels) of an inode (numbered from 1)."""
        pos = (ino - 1) * 128
        raw = self.block(self.inode_blocks[pos // self.bs])[pos % self.bs:pos % self.bs + 128]
        size, = struct.unpack_from('<Q', raw, 0)
        mode, = struct.unpack_from('<H', raw, 32)
        return size, mode, struct.unpack_from('<16I', raw, 36), raw[100]

    def read(self, ino):
        size, _, pointers, levels = self.stat(ino)
        parts = [self.block(b) if b is not None else bytes(self.bs) for b in self._map(size, pointers, levels)]
        return b''.join(parts)[:size]

    def entries(self, ino):
        """[(name, inode)] of a directory, without '.' and '..'."""
        data, out = self.read(ino), []
        for pos in range(0, len(data), 32):
            child, length = struct.unpack_from('<IB', data, pos)
            if not child:
                continue
            if length <= 27:
                name = data[pos + 5:pos + 5 + length]
            else:                                  # long name: index of a block in the long-name file
                index, = struct.unpack_from('<I', data, pos + 8)
                lb = self.block(self.long_blocks[index])
                name = lb[2:2 + struct.unpack_from('<H', lb, 0)[0]]
            name = name.decode('latin1')
            if name not in ('.', '..'):
                out.append((name, child))
        return out

    def lookup(self, path):
        ino = 1
        for part in path.strip('/').split('/'):
            ino = dict(self.entries(ino))[part]
        return ino

    def extract(self, ino, dest):
        """Copy a directory tree out (regular files, directories and symlinks)."""
        os.makedirs(dest, exist_ok=True)
        for name, child in self.entries(ino):
            size, mode, _, _ = self.stat(child)
            path = os.path.join(dest, name)
            kind = mode & S_IFMT
            if kind == S_IFDIR:
                self.extract(child, path)
            elif kind == S_IFLNK:
                if os.path.lexists(path):
                    os.remove(path)
                os.symlink(self.read(child).decode('latin1'), path)
            elif kind == S_IFREG:
                with open(path, 'wb') as out:
                    out.write(self.read(child))
                os.chmod(path, 0o755 if mode & 0o111 else 0o644)


def partition(f, mbr_type):
    """Byte offset of the first MBR primary partition of the given type (177 = SYNC 3 /fs/mp)."""
    f.seek(0)
    mbr = f.read(512)
    for i in range(4):
        entry = 446 + 16 * i
        if mbr[entry + 4] == mbr_type:
            return struct.unpack_from('<I', mbr, entry + 8)[0] * 512
    raise ValueError('no partition of type %d' % mbr_type)


if __name__ == '__main__':
    if len(sys.argv) != 4:
        sys.exit('usage: mkqnx6.py FILE OFFSET SIZE')
    with open(sys.argv[1], 'r+b') as fh:
        make(fh, int(sys.argv[2], 0), int(sys.argv[3], 0))

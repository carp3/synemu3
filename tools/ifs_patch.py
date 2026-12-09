#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Replace files in an uncompressed QNX boot IFS by appending new data and
repointing the directory entry. Other files keep their offsets, so XIP
executables with absolute paddrs remain valid."""
import struct, sys
from ucl import ifs_decompress

HFMT = '<IHBBHHIIIIIIIII'

def unpack(fw):
    """Compressed boot image -> the same image stored uncompressed (startup code + plain image filesystem)."""
    v = list(struct.unpack_from(HFMT, fw, 8))
    image = ifs_decompress(fw)
    assert image[:7] == b'imagefs'
    head = bytearray(fw[:8 + v[11]])                   # 8-byte jump + startup header + startup code
    head[14] &= ~0x0c                                  # flags1: clear the compression bits
    struct.pack_into('<I', head, 44, v[11] + len(image))  # stored_size = startup + image
    return bytes(head) + image


def patch(buf, replacements, additions=None):
    """additions: {path: data} new regular files; their dirents go into the zero slack
    between the directory table and the first file, so no existing offset moves."""
    buf = bytearray(buf)
    v = list(struct.unpack_from(HFMT, buf, 8))
    base = 8 + v[11]                       # startup_size -> imagefs start
    assert buf[base:base+7] == b'imagefs'
    hd, do = struct.unpack_from('<II', buf, base + 12)
    body = bytearray(buf[base:-4])         # strip checksum word
    p = do; done = set(); maxino = 0; first = len(body); mtime = 0
    while p < hd:
        sz, xo, ino, mode = struct.unpack_from('<HHII', body, p)
        if sz == 0: break
        if mode & 0o170000 == 0o100000:
            name = body[p+32:p+sz].split(b'\0')[0].decode()
            if name in replacements:
                data = replacements[name]
                off = (len(body) + 3) & ~3
                body += b'\0' * (off - len(body)) + data
                struct.pack_into('<II', body, p + 24, off, len(data))
                done.add(name)
            first = min(first, struct.unpack_from('<I', body, p + 24)[0])
            mtime = struct.unpack_from('<I', body, p + 20)[0]
        maxino = max(maxino, ino & 0xfffffff)
        p += (sz + 3) & ~3
    for name, data in (additions or {}).items():
        nb = name.encode() + b'\0'
        sz = (32 + len(nb) + 3) & ~3
        if p + sz + 4 > first: raise SystemExit('no dirent slack left for ' + name)
        off = ((base + len(body) + 4095) & ~4095) - base   # page-aligned in the image: shared objects get mmapped
        body += b'\0' * (off - len(body)) + data
        maxino += 1
        ent = struct.pack('<HHIIIIIII', sz, 0, 0xc0000000 | maxino, 0o100777, 0, 0, mtime, off, len(data)) + nb
        body[p:p + sz] = ent + b'\0' * (sz - len(ent))
        p += sz
    if additions:
        body[p:p + 4] = b'\0' * 4
        struct.pack_into('<I', body, 12, p + 4)      # hdr_dir_size
    missing = set(replacements) - done
    if missing: raise SystemExit(f'not found in IFS: {missing}')
    total = ((len(body) + 3) & ~3) + 4
    body += b'\0' * (total - 4 - len(body))
    struct.pack_into('<I', body, 8, total)
    acc = sum(struct.unpack('<%dI' % ((total - 4)//4), body)) & 0xffffffff
    img = bytes(body) + struct.pack('<I', (-acc) & 0xffffffff)
    v[10] = v[11] + total; v[12] = v[11] + total; v[14] = total
    head = bytearray(buf[:base]); struct.pack_into(HFMT, head, 8, *v)
    return bytes(head) + img

def read_file(buf, name):
    v = struct.unpack_from(HFMT, buf, 8); base = 8 + v[11]
    hd, do = struct.unpack_from('<II', buf, base + 12); p = base + do
    while p < base + hd:
        sz, xo, ino, mode = struct.unpack_from('<HHII', buf, p)
        if sz == 0: break
        if mode & 0o170000 == 0o100000 and buf[p+32:p+sz].split(b'\0')[0].decode() == name:
            off, fs = struct.unpack_from('<II', buf, p + 24)
            return bytes(buf[base+off:base+off+fs])
        p += (sz + 3) & ~3
    raise KeyError(name)

def poke(buf, name, vaddr_or_off, data, expect=None, vbase=None):
    """Overwrite bytes of a file inside the IFS without moving it (safe for XIP executables).
    With vbase, vaddr_or_off is a vaddr in an ELF whose first PT_LOAD starts at file offset 0."""
    buf = bytearray(buf)
    v = struct.unpack_from(HFMT, buf, 8); base = 8 + v[11]
    hd, do = struct.unpack_from('<II', buf, base + 12); p = base + do
    while p < base + hd:
        sz, xo, ino, mode = struct.unpack_from('<HHII', buf, p)
        if sz == 0: break
        if mode & 0o170000 == 0o100000 and buf[p+32:p+sz].split(b'\0')[0].decode() == name:
            off, fs = struct.unpack_from('<II', buf, p + 24)
            o = base + off + (vaddr_or_off - vbase if vbase is not None else vaddr_or_off)
            if expect is not None and bytes(buf[o:o+len(expect)]) != expect:
                raise SystemExit(f'{name}+{vaddr_or_off:#x}: unexpected bytes {buf[o:o+len(expect)].hex()}')
            buf[o:o+len(data)] = data
            # fix checksum (last word of imagefs makes the sum zero)
            total = struct.unpack_from('<I', buf, base + 8)[0]
            acc = sum(struct.unpack_from('<%dI' % ((total - 4)//4), buf, base)) & 0xffffffff
            struct.pack_into('<I', buf, base + total - 4, (-acc) & 0xffffffff)
            return bytes(buf)
        p += (sz + 3) & ~3
    raise KeyError(name)

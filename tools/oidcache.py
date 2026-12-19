#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Fill the unit's AsBuilt value cache (DPS) from config/asbuilt.json before a boot.

On the unit, the values the VMCU sends for the AsBuilt OIDs (major 0xA0) are also kept in a raw 1 KiB block
near the end of the eMMC (lseek64(/dev/hd0, -0xFF400, SEEK_END)), one byte per OID (two for the 16-bit ones).
SS_SetRegion reads that block early at boot, before the VMCU link is up, to write /tmp/ExportRegion.txt:
COUNTRY from OIDs 42/43, NAVIGATION from OID 53, and REGION from the country. NAV_ReadSDKVersion mounts the
navigation images only with NAVIGATION=ENABLED, so with a blank cache the unit starts as region NA, without
navigation (no Navigation tab, no NAV_Manager).

In the emulator nothing fills the block (the firmware writes it, but not on this emulated unit; see CLAUDE.md),
so run.py calls seed() on out/state.qcow2 with QEMU stopped.

The block layout (OID -> byte offset) is SS_SetRegion's table of 32-byte entries
{index, flags, flags, offset, major | minor << 16, ...}. It is read from the boot image built from your firmware
(out/fw/QNX-IFS) and cached in out/oidcache.json.

Usage: oidcache.py STATE.qcow2   (fill the block now; QEMU must not be running)"""
import json, os, struct, subprocess, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import qimg
sys.path.insert(0, os.path.join(ROOT, 'web'))
CACHE_FROM_END = 0xFF400          # SS_SetRegion's raw read of the OID cache: SEEK_END - 0xFF400, up to 1 KiB
TABLE_JSON = os.path.join(ROOT, 'out', 'oidcache.json')


def tool(name):
    p = os.path.join(ROOT, 'bin', name + ('.exe' if os.name == 'nt' else ''))
    return p if os.path.exists(p) else name


def find_table(elf):
    """[(offset, major, minor)] from SS_SetRegion: consecutive 32-byte entries numbered 1, 2, 3 ..."""
    for start in range(0, len(elf) - 96, 4):
        if struct.unpack_from('<I', elf, start)[0] != 1:
            continue
        rows, i = [], 1
        while start + 32 * i <= len(elf):
            w = struct.unpack_from('<8I', elf, start + 32 * (i - 1))
            if w[0] != i or w[3] >= 1024 or (w[4] & 0xffff) != 0xa0:
                break
            rows.append((w[3], w[4] & 0xffff, w[4] >> 16)); i += 1
        if len(rows) >= 100:
            return rows
    return None


def table():
    if os.path.exists(TABLE_JSON):
        return [tuple(r) for r in json.load(open(TABLE_JSON))]
    import ifs_patch
    ifs = os.path.join(ROOT, 'out', 'fw', 'QNX-IFS')
    rows = find_table(ifs_patch.read_file(ifs_patch.unpack(open(ifs, 'rb').read()), 'usr/bin/SS_SetRegion'))
    if not rows:
        raise RuntimeError('OID table not found in SS_SetRegion (different firmware?)')
    with open(TABLE_JSON, 'w') as f:
        json.dump(rows, f)
    return rows


def values():
    """(major, minor) -> bytes, computed like vmcu.py answers the OIDs (vmcu_oidmap.json + config/asbuilt.json)."""
    import asbuilt
    de = asbuilt.de_bytes(asbuilt.load())
    out = {}
    fw = asbuilt.vmcu_fw()                             # optional VMCU tables: its own OID map and value lengths win
    fields = {(fl['major'], fl['minor']): fl['bits'] for fl in
              json.load(open(os.path.join(ROOT, 'vmcu_oidmap.json')))['fields'] if fl['bits']}
    fields.update(fw['asbuilt'])
    for oid, bits in fields.items():
        v = 0
        for d, b, bit in bits:
            v = v << 1 | ((de[d][b] >> bit) & 1 if d in de and b < len(de[d]) else 0)
        w = 2 if len(bits) > 8 else 1                  # 16-bit fields: two bytes, little-endian, as the VMCU sends them
        w = fw['oid'].get(oid, (w,))[0]
        out[oid] = (v & ((1 << 8 * w) - 1)).to_bytes(w, 'little')
    return out


def seed(state):
    """Write the OID values into the cache block of a stopped disk image (keeps the bytes of other OIDs)."""
    info = json.loads(subprocess.run([tool('qemu-img'), 'info', '--output=json', state],
                                     capture_output=True, text=True, check=True).stdout)
    pos = info['virtual-size'] - CACHE_FROM_END
    with tempfile.TemporaryDirectory() as tmp:
        cur = os.path.join(tmp, 'cur.bin')
        spec = json.dumps({'driver': 'raw', 'offset': pos, 'size': 1024,
                           'file': {'driver': 'qcow2', 'file': {'driver': 'file', 'filename': os.path.abspath(state)}}})
        subprocess.run([tool('qemu-img'), 'convert', '-O', 'raw', 'json:' + spec, cur], check=True)
        blk = bytearray(open(cur, 'rb').read())
        old = bytes(blk)
        vals = values()
        for off, major, minor in table():
            v = vals.get((major, minor))
            if v is not None:
                blk[off:off + len(v)] = v
        if bytes(blk) == old:
            return False
        qimg.write(state, pos, bytes(blk))        # not qemu-io write -s: text mode on Windows (qimg.py)
        return True


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print('AsBuilt cache', 'updated' if seed(sys.argv[1]) else 'already up to date')

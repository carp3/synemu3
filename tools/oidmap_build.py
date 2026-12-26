#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""oidmap_build.py DIR - build vmcu_oidmap.json from test starts: which bits of the AsBuilt (DE00..DE08) each value (OID) sets.

At a start VS_DiagService asks the VMCU for the AsBuilt values one by one and writes what it made of them to
/fs/rwdata/DE_BYTES.xml. For start K (0..8), vmcu.py answers value number i (1, 2, 3 ... in the order SYNC asks) with 1 if bit K
of i is set, else with 0 (out/oid_exp holds "K 01"), and writes the order to out/oid_list.txt. DIR has both files of each start
as K.xml and K.list. Read over all starts, a bit of the AsBuilt then spells the number of the value whose lowest bit it is.
A value reaches up from there to the next value's lowest bit. Two values can share a bit (90 and 342), then only one is found:
a value without a place keeps the one that an earlier map has. Nothing else is used: no table, no file of a VMCU."""
import json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def de_bytes(path):
    return {m[1]: [int(b, 16) for b in m[2].split()] for m in re.finditer(r'<(DE0\d)>([^<]*)</', open(path).read())}


def main(folder):
    count = len([f for f in os.listdir(folder) if f.endswith('.xml')])
    orders = {open(os.path.join(folder, f'{k}.list')).read() for k in range(count)}
    if len(orders) != 1: sys.exit('SYNC did not ask in the same order at each start')
    oids = [tuple(map(int, t.split(':'))) for t in orders.pop().split()]
    if len(oids) >= 1 << count: sys.exit('too few starts for this many values')
    runs = [de_bytes(os.path.join(folder, f'{k}.xml')) for k in range(count)]
    lowest, always = {}, set()                            # (DE, bit from the left) -> number; bits that were 1 in every start
    for de, row in runs[0].items():
        for p in range(len(row) * 8):
            n = sum((r[de][p // 8] >> 7 - p % 8 & 1) << k for k, r in enumerate(runs))
            if 1 <= n <= len(oids): lowest[(de, p)] = n
            elif n == (1 << count) - 1: always.add((de, p))
    fields, twice = [], []
    path = os.path.join(ROOT, 'vmcu_oidmap.json')
    before = {(f['major'], f['minor']): f['bits'] for f in json.load(open(path))['fields']} if os.path.exists(path) else {}
    for i, (major, minor) in enumerate(oids, 1):
        at = [p for p, n in lowest.items() if n == i]
        if len(at) != 1:
            if at: twice.append(minor)
            fields.append({'major': major, 'minor': minor, 'bits': before.get((major, minor), [])}); continue
        de, p = at[0]; bits = [p]
        while bits[-1] % 8 and (de, bits[-1] - 1) not in lowest: bits.append(bits[-1] - 1)
        above = [bits[-1] - 1 - j for j in range(8)]      # a value of two bytes, answered with one, leaves 0xFF in the byte above
        if len(bits) == 8 and all((de, q) in always for q in above): bits += above
        fields.append({'major': major, 'minor': minor, 'bits': [[de, q // 8, 7 - q % 8] for q in reversed(bits)]})
    with open(path, 'w') as f:
        rows = ',\n'.join(json.dumps(x, separators=(',', ':')) for x in fields)
        f.write('{"about": "AsBuilt OIDs -> DE bits (highest first), found by test starts, see tools/oidmap_build.py",\n"fields": [\n' + rows + '\n]}\n')
    print(len(oids), 'values,', sum(bool(x['bits']) for x in fields), 'with a place;', 'without:', [x['minor'] for x in fields if not x['bits']], 'more than one place:', twice)
    print('two bytes:', [x['minor'] for x in fields if len(x['bits']) > 8], 'widths:', sorted({len(x['bits']) for x in fields}))


if __name__ == '__main__': main(sys.argv[1])

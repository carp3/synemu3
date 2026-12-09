#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build out/emmc.qcow2: a copy-on-write overlay over out/ford-emmc.raw (made by prepare.py from the firmware)
with small binary patches to files on the eMMC (qnx6 stores these files contiguously).
The raw image itself is never written.  Usage: emmc_patch.py [RAW]"""
import os, subprocess, sys, tempfile, mmap
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qnx6

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RAW = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'out', 'ford-emmc.raw')
OUT = os.path.join(ROOT, 'out', 'emmc.qcow2')


def tool(name):
    p = os.path.join(ROOT, 'bin', name)
    return p if os.path.exists(p) else name

# (description, context bytes before the patch, original bytes, new bytes)
PATCHES = [
    # SS_System_Diag_Service, SSDiagCCPUImageUpdateTimeoutHandler @0x10851c:
    #   movw r0,#0x2426 ; bl SendCmdToIPC   (0x2426 = "tear down the VMCU link")
    # -> mov r0,#0 ; nop.  The boot-time image updater reports "update start" and then fails
    # ("Sign Error"), so the timer fires and drops the VMCU link every 3 s.
    ('diag: no VMCU teardown on CCPU image-update timeout',
     bytes.fromhex('e4ffff1a'), bytes.fromhex('260402e3 63ffffeb'), bytes.fromhex('0000a0e3 00f020e3')),
    # VS_DiagService isCalibrationUpdateRequired @0x1149e4 (returns 1 iff its DPS AsBuilt copy is flagged invalid)
    # -> mov r0,#1 ; bx lr: fetch the AsBuilt OIDs from the VMCU (vmcu.py <- config/asbuilt.json) on every boot.
    # The host config is the source of truth; with a persistent state.qcow2 the unit otherwise trusts its DPS copy,
    # and once that copy was stored blank (guest out of memory, 2026-12-08) every boot came up NA / Nav disabled
    # (SS_SetRegion -> NAVIGATION=DISABLED -> NAV_ReadSDKVersion mounts no Nav IFS -> no NAV_Manager).
    ('diag: always refresh AsBuilt (DE) data from the VMCU',
     b'', bytes.fromhex('4c309fe5 4c209fe5 03308fe0 10402de9 021093e7 142f02e3 0040a0e1 022091e7 020b12e3 0600000a'
                        '2c209fe5 cd0100e3'),
     bytes.fromhex('0100a0e3 1eff2fe1 03308fe0 10402de9 021093e7 142f02e3 0040a0e1 022091e7 020b12e3 0600000a'
                   '2c209fe5 cd0100e3')),
]

# Whole-file edits: (description, path on the /fs/mp partition, [(old, new), ...]).  The file
# must appear verbatim (contiguously) exactly once in the image; replacements keep its length.
FILE_PATCHES = [
    # ss_launch_config.cfg column 5 is the CPU runmask. 0x02 = "core 1 only", but the VM has one
    # core, so posix_spawn() fails with EINVAL for VS_DiagService (-> no DE/as-built data, no
    # SS_DECache), VS_Illumination, devproxy, NAV_* ...  Allow both cores instead.
    ('launch config: core-1-only runmask 0x02 -> 0x03',
     'etc/system/config/ss_launch_config.cfg', [(b'| 0x02 |', b'| 0x03 |'),
     # -smp 2: the waitfor rows are "launch critical" (column j): if one fails, the rest of its group is skipped.
     # waitfor's default timeout is 15 s, and with two cores the launcher reaches the HMI / Navigation groups
     # before startup_gf.sh has finished mounting fordhmi.ifs / the NAV IFS -> waitfor exits 1, fordhmi and
     # NAV_Manager are never launched (black screen). One core is just slow enough to hide it. Wait 300 s.
     (b'/fs/mp/NAV/IsIfsMounted.txt                     |', b'/fs/mp/NAV/IsIfsMounted.txt 300                 |'),
     (b'/fs/mp/NAV/IsIfs2Mounted.txt                    |', b'/fs/mp/NAV/IsIfs2Mounted.txt 300                |'),
     (b'/fs/mp/fordhmi/bin/fordhmi                      |', b'/fs/mp/fordhmi/bin/fordhmi 300                  |'),
     (b'/dev/socket                                     |', b'/dev/socket 300                                 |')]),
]

def main():
    raw = os.path.abspath(RAW)
    f = open(raw, 'rb'); m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
    vol = qnx6.Volume(f, qnx6.partition(f, 177))
    edits = []
    for desc, path, reps in FILE_PATCHES:
        data = vol.read(vol.lookup(path))
        i = m.find(data)
        if i < 0 or m.find(data, i + 1) >= 0:
            sys.exit(f'{desc}: file not found exactly once (fragmented?)')
        new = data
        for old, rep in reps:
            assert len(old) == len(rep); new = new.replace(old, rep)
        edits.append((desc, i, new))
    for desc, ctx, old, new in PATCHES:
        i = m.find(ctx + old)
        if i < 0 or m.find(ctx + old, i + 1) >= 0:
            sys.exit(f'{desc}: pattern not found exactly once')
        edits.append((desc, i + len(ctx), new))
    if os.path.exists(OUT): os.unlink(OUT)
    subprocess.run([tool('qemu-img'), 'create', '-q', '-f', 'qcow2', '-b', raw, '-F', 'raw', OUT], check=True)
    for desc, off, new in edits:
        with tempfile.NamedTemporaryFile(delete=False) as t: t.write(new)
        subprocess.run([tool('qemu-io'), '-f', 'qcow2', '-c', f'write -s {t.name} {off} {len(new)}', OUT],
                       check=True, capture_output=True)
        os.unlink(t.name)
        print(f'{off:#x}: {desc}')
    print('wrote', OUT)

if __name__ == '__main__':
    main()

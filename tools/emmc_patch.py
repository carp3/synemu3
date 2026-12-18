#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build out/emmc.qcow2: a copy-on-write overlay over out/ford-emmc.raw (made by prepare.py from the firmware)
with small binary patches to files on the eMMC (qnx6 stores these files contiguously).
The raw image itself is never written.  Usage: emmc_patch.py [--update] [RAW]

--update: apply patches that an existing out/emmc.qcow2 lacks, in place, and keep its time stamp. Rebuilding it
would make run.py discard out/state.qcow2 (the unit's settings); the patched blocks are firmware files the unit
never writes, so its own writes on top stay valid. run.py calls this when the patch list changes (STAMP)."""
import hashlib, os, subprocess, sys, tempfile, mmap
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qnx6, qimg

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARGS = [x for x in sys.argv[1:] if x != '--update']
UPDATE = '--update' in sys.argv[1:]
RAW = ARGS[0] if ARGS else os.path.join(ROOT, 'out', 'ford-emmc.raw')
OUT = os.path.join(ROOT, 'out', 'emmc.qcow2')
STAMP = os.path.join(ROOT, 'out', 'emmc.qcow2.patches')


def tool(name):
    p = os.path.join(ROOT, 'bin', name + ('.exe' if os.name == 'nt' else ''))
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
    # The function above returns 1 until a DE update has been done in this boot (1 - this->updated, this+0x3c), not
    # a DPS validity flag. One of its callers is concludeCalibrationUpdate @0x1212fc, run when the refresh has
    # finished: only if it returns 0 does it touch $CALDATA_UPDATE_FLAG and call publishCalAvailableNtfy @0x121028,
    # which creates /fs/tmpfs/VS_DIAG_SERVICE_CONFIG_SHARED_MEM and publishes CalSrv/Availability. On a normal boot
    # checkAndStartCalibrationUpdate @0x122734 publishes it already, but not on a new unit (BOOT_COUNT=1, DE bytes
    # in the DPS not yet consistent): there conclude is the only way. With the patch above it never published, so
    # every reader of the calibration service failed (HMI_AL: "Unable to initialize VSCalServiceInterface,
    # status -2"), HMI_AL sent no GBL_ThemeData, fordhmi created no QML root: the black first boot.
    # Here conclude tests the field itself: bl <fn> ; cmp r0,#0 -> ldr r0,[r7,#0x3c] ; cmp r0,#1 (r7 = this).
    ('diag: publish the calibration service after the first-boot DE refresh',
     bytes.fromhex('052094e7 033092e7 020b13e3 4400001a f8619fe5 0700a0e1'), bytes.fromhex('abcdffeb 000050e3'),
     bytes.fromhex('3c0097e5 010050e3')),
]

# Wi-Fi driver devnp-ti18xx_omap5.so (inside the UCL-compressed /fs/mp/ifs/second-ifs), cmdMbox_SendCommand
# @0x68cf4: movw r3,#0x3a98 (15000) -> #0xfa98 (64152), the ms the driver waits for a firmware command to
# complete. Its interrupt and timer pulses run at priority 21; while the unit boots, the HMI (30), the eMMC
# driver working for it and SS_SCM_IPC (60) keep both emulated CPUs busy for longer than that. The driver then
# resets the chip, often several times in a row ("Recovery already in progress, run again!"), and its scan
# concentrator is left with a request that never completes: wpa_supplicant stays in SCANNING and the HMI's
# network list stays empty until the next boot. The changed byte (imm4 of the movw) is a literal in the
# NRV2B stream, so it is patched in place; the image's 32-bit word checksum (its last word) is changed to keep the
# sum at zero. wifi_timeout() finds both in the decoded stream, so any firmware with the same driver code works
# (NU5T-14G381-AD and -AE place them differently). Both bytes must be literals in the stream (they are in both).
def wifi_timeout(vol, m):
    import struct, ucl
    d = vol.read(vol.lookup('ifs/second-ifs'))
    at = m.find(d)
    if at < 0 or m.find(d, at + 1) >= 0:
        sys.exit('wifi driver: /fs/mp/ifs/second-ifs not found exactly once (fragmented?)')
    lit = {}; img = ucl.ifs_decompress(d, lit)
    movw = bytes.fromhex('983a03e3')                        # movw r3, #0x3a98 (15000 ms)
    hits = [i for i in range(0, len(img) - 3, 4) if img[i:i + 4] == movw]
    if len(hits) != 1:
        sys.exit(f'wifi driver: timeout instruction found {len(hits)} times (unsupported firmware?)')
    t = hits[0] + 2                                         # byte holding imm4: 0x03 -> 0x0f = 0xfa98 (64152 ms)
    total = struct.unpack_from('<I', img, 8)[0]             # imagefs size; its last word makes the word sum zero
    old = struct.unpack_from('<I', img, total - 4)[0]
    new = struct.pack('<I', (old - ((0x0f - 0x03) << 8 * (t % 4))) & 0xffffffff)
    edits = [('wifi driver: firmware command timeout 15 s -> 64 s', t, bytes([0x0f]))]
    edits += [('wifi driver: keep second-ifs checksum (for the timeout change)', total - 4 + k, new[k:k + 1])
              for k in range(4) if new[k] != img[total - 4 + k]]
    out = []
    for desc, o, b in edits:
        if o not in lit: sys.exit(f'{desc}: byte is not a literal in the compressed stream (unsupported firmware?)')
        out.append((desc, at + lit[o], b))
    return out

# APP_SUM's write patrol: to keep old flash cells readable, the unit rewrites its whole apps partition and every map
# image in place (64 KiB read + write, 50 ms pause, sync) when the last round is 6 months old, or when it finds no
# record of one, which is the case on every new image here. Half of the first hours of running went into copying
# 1.5 GB onto itself: the eMMC driver busy all the time, and state.qcow2 grown by the same amount. Its record
# (sectors 16-23 of the disk, before the first partition): u32 time of the last round, u32, 25 items of 0x48 bytes
# (name, u64 blocks done at +0x38, u32 pending at +0x40), u32 magic at +0x710. Write one with nothing pending; time 0
# makes the unit count from the current start, so no round ever becomes due. A round already begun ends with it.
# The record is written only over zeros (no record yet) or over a record of the unit's own (its magic number in
# place); anything else in those sectors means another disk layout, and nothing is written.
PATROL_AT, PATROL_MAGIC = 0x2000, bytes.fromhex('afbeadde')

def patrol_done():
    rec = bytearray(0x1000)
    for i, name in enumerate((b'APPS', b'DPS')): rec[8 + i * 0x48:8 + i * 0x48 + len(name)] = name
    rec[0x710:0x714] = PATROL_MAGIC
    return 'flash refresh (write patrol): nothing to do', PATROL_AT, bytes(rec)

def patrol_check(cur, where):
    if any(cur) and cur[0x710:0x714] != PATROL_MAGIC:
        sys.exit(f'flash refresh (write patrol): sectors 16-23 of {where} hold neither zeros nor a patrol record '
                 '(unsupported disk layout?)')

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
    edits += wifi_timeout(vol, m)
    patrol_check(m[PATROL_AT:PATROL_AT + 0x1000], os.path.basename(raw))
    edits.append(patrol_done())
    times = None
    if UPDATE and os.path.exists(OUT):
        times = os.stat(OUT)
        apply(OUT, edits)
        # Layers above (maps.qcow2 from tools/emmc_grow.py, then run.py's state.qcow2) show the new bytes through
        # their backing files unless they hold their own copy of that cluster: qcow2 copies a whole 64 KiB cluster
        # when the guest writes any part of it. Patch those copies too.
        for layer in ('maps.qcow2', 'state.qcow2'):
            path = os.path.join(ROOT, 'out', layer)
            if os.path.exists(path): apply(path, edits)
    else:
        if os.path.exists(OUT): os.unlink(OUT)
        subprocess.run([tool('qemu-img'), 'create', '-q', '-f', 'qcow2', '-b', raw, '-F', 'raw', OUT], check=True)
        apply(OUT, edits, check=False)
    with open(STAMP, 'w') as f: f.write(patch_id() + '\n')
    print('updated' if times else 'wrote', OUT)

def apply(img, edits, check=True):
    """Write the edits into img; with check, only those it doesn't show yet, keeping img's time stamp."""
    times = os.stat(img)
    if check:
        todo = []
        for e in edits:
            cur = read(img, e[1], len(e[2]))
            if cur == e[2]: continue
            if e[1] == PATROL_AT: patrol_check(cur, os.path.basename(img))
            todo.append(e)
        edits = todo
    for desc, off, new in edits:
        qimg.write(img, off, new)           # not qemu-io write -s: it reads its file in text mode on Windows (qimg.py)
        print(f'{os.path.basename(img)} {off:#x}: {desc}')
    if check: os.utime(img, ns=(times.st_atime_ns, times.st_mtime_ns))

def read(img, off, n):
    """n bytes at off of a qcow2 image (qemu-io prints them as hex)."""
    r = subprocess.run([tool('qemu-io'), '-r', '-U', '-f', 'qcow2', '-c', f'read -v {off} {n}', img],
                       check=True, capture_output=True, text=True).stdout
    return bytes.fromhex(''.join(l.split(':', 1)[1].split('  ')[1] for l in r.splitlines() if l[:8].isalnum() and ':  ' in l))

def patch_id():
    """Identifies this patch list; run.py compares it with STAMP."""
    return hashlib.sha256(repr((PATCHES, FILE_PATCHES, 'wifi_timeout v1', patrol_done())).encode()).hexdigest()

if __name__ == '__main__':
    main()

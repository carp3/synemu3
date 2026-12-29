#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the emulator boot image out/QNX-IFS-emu from the firmware's QNX-IFS (out/fw/QNX-IFS).

The firmware boot image is UCL-compressed. It is unpacked, then files are added or replaced and a few
instructions are changed in place (each change below says why). Nothing of the firmware is stored in this repo.
"""
import re, struct, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import ifs_patch
here = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(here))
import features, hashlib
src = here / 'out' / 'fw' / 'QNX-IFS'
dst = here / 'out' / 'QNX-IFS-emu'
STAMP = here / 'out' / 'QNX-IFS-emu.built'
feat = features.load()
screen = features.screen(feat)                                 # panel number, size, graphics.conf


def update_libraries():
    """A Windows package updated in place has the new guest libraries in prebuilt/ only (prepare.py copied the old ones)"""
    shim = here / 'src' / 'shim'
    if not (shim / 'prebuilt').is_dir() or not (shim / 'out' / 'libscreen.so.1').exists(): return
    for f in (shim / 'prebuilt').iterdir():
        to = shim / 'out' / f.name
        if f.is_file() and (not to.exists() or to.read_bytes() != f.read_bytes()): to.write_bytes(f.read_bytes())


update_libraries()


def build_id():
    """what the image depends on besides the firmware: this script, the guest libraries and the features"""
    h = hashlib.sha256(f'sound={feat["sound"]}'.encode())
    if feat.get('lite'):
        h.update(b'lite-shell')
    h.update(repr(sorted(screen.items())).encode())
    for p in [Path(__file__), Path(ifs_patch.__file__)] + sorted((here / 'src' / 'shim' / 'out').glob('*.so*')) + \
             sorted((here / 'src' / 'shim' / 'out').glob('synemu-files')) + sorted((here / 'src' / 'shim' / 'prebuilt').glob('synemu-files')):
        h.update(p.read_bytes())
    return h.hexdigest()


if '--if-needed' in sys.argv:                                  # run.py, at every start
    if dst.exists() and STAMP.exists() and STAMP.read_text() == build_id(): sys.exit()
    print('updating the boot image', flush=True)


buf = ifs_patch.unpack(src.read_bytes())
# mount_ifs: the call at +0x176c picks how a secondary IFS (renderer, NAV, quickapps ...) is brought into memory.
# Its normal answer maps the file in place, which assumes the eMMC driver's page-aligned buffers and ends in a
# kernel page-alignment assertion (mm_pte) here. Answer 5 instead (load the image into RAM).
buf = ifs_patch.poke(buf, 'usr/bin/mount_ifs', 0x176c, bytes.fromhex('0500a0e3'),   # mov r0, #5
                     expect=bytes.fromhex('ebfdffeb'))
cc = ifs_patch.read_file(buf, 'etc/configure_console.sh')
cc += b'''
#### synemu3: root shell on /dev/ser1 (QEMU serial0)
waitfor /dev/ser1
on -t /dev/ser1 /bin/ksh -l &
#### synemu3: dedicated root shell on UART4 (QEMU serial3 -> out/shell2.sock, SPI 70 = vector 102).
#### Nothing in the firmware uses UART4, so unlike /dev/ser1 (= /dev/console) no other reader steals input.
devc-seromap -e -F -b115200 -u4 -c48000000/16 0x4806e000^2,102 &
waitfor /dev/ser4 10
#### It is started once: exit or Ctrl-D (web Terminal) would leave the unit without it until a restart, so this shell
#### ignores both. (A loop that starts it again does not work: started from a background subshell, ksh gets no
#### terminal session and exits at once.)
echo 'set -o ignoreeof; alias exit="echo This shell stays open: close the page instead."; alias logout=exit' > /dev/shmem/ser4.rc
ENV=/dev/shmem/ser4.rc on -t /dev/ser4 /bin/ksh -l &

#### synemu3: the unit's side of the web file manager (src/shim/files.c; exits at once without the file pipe)
[ -x /proc/boot/synemu-files ] && on -p 15 /proc/boot/synemu-files &

#### synemu3: fake display detection (I2C display probing is not emulated).
#### panel number (features.py SCREENS; 8 = SDM8_SHARP, 8" 800x480) -> what disp_rsrmgr reports to clients;
#### graphics.conf symlink + DM_detection_ntfy -> what screen and the boot script wait for.
ln -sP /usr/lib/graphics/omap5430ES2_0/graphics_@G@.conf /usr/lib/graphics/omap5430ES2_0/graphics.conf
#### synemu3: programs that search /usr/lib before /proc/boot (mods with their own LD_LIBRARY_PATH) must get our libraries too:
#### the PowerVR ones there need the real GPU. Links in the path manager's memory; no file changes.
for l in libscreen.so.1 libEGL.so.1 libGLESv2.so.1 libdce.so.1 libmemmgr.so.1; do
  [ -f /proc/boot/$l ] && ln -sP /proc/boot/$l /usr/lib/$l
done
(
  waitfor /dev/disp_rm 120
  echo > /tmp/DM_detection_ntfy
) &
(
  waitfor /fs/rwdata 120
  mkdir -p /fs/rwdata/.flags
  print -n "\\@P@" > /fs/rwdata/.flags/DRM_displaytype_persistence
  #### fordhmi keeps its settings (incl. GlobalSource region) in ALPersistence/SourceSettings.ini, but this
  #### directory is missing on the dumped image -> every boot was a "first boot": the HMI started as NA and
  #### rebuilt its views when the AL reported Europe ~30 s in, racing async widget loads -> fordhmi SIGSEGV
  #### (ViewManager::widgetLoaded). With the directory the HMI saves the region at shutdown; on a fresh state
  #### seed the EU region from SS_SetRegion's export so even the first boot starts as EU.
  #### /fs/rwdata exists as an empty dir before hd0t181 is mounted over it: wait for the real mount
  n=0; while [ $n -lt 180 ] && ! mount | grep -q ' on /fs/rwdata '; do sleep 1; n=$((n+1)); done
  mkdir -p /fs/rwdata/ALPersistence
  S=/fs/rwdata/ALPersistence/SourceSettings.ini
  waitfor /tmp/ExportRegion.txt 60
  if [ ! -s $S ] && [ ! -s /fs/rwdata/ALPersistence/SourceSettings_tmp.ini ]; then
    . /tmp/ExportRegion.txt
    if [ "$REGION" = "EU" ] && [ -n "$COUNTRY" ]; then
      print "[GlobalSource]\\ndestinationCountry=$((16#$COUNTRY))\\nregionalVariant=3" > $S
    fi
  fi
) &
#### SS_SCM_IPC (the CCPU's side of the VMCU link) is started once, by /etc/scripts/launch_ComPackage.sh, right after
#### NS_SharedMem (priority 12, not waited for) and after at most 15 s for NS_NPPService. When those come up late (slow
#### host, one CPU) it exits at once and nothing starts it again: no link, no AsBuilt, black HMI. Start it again
#### until it has stayed up for 30 s; then leave it alone (it must not come back during a shutdown).
(
  waitfor /fs/mp/bin/slay 300
  waitfor /dev/mq/NS_NPPService 300
  waitfor /apps/SS_SCM_IPC 300
  sleep 4
  export PASA_RWDATA_PATH=/fs/rwdata CPUROOT=/fs TMPDIR=/fs/tmpfs GF_ROOT=/fs/mp GF_APPS=/fs/mp/apps
  export PATH=/proc/boot:/bin:/sbin:/usr/bin:/usr/sbin:/apps
  export LD_LIBRARY_PATH=/proc/boot:/lib:/lib/dll:/usr/lib:/apps/lib
  up=0; tries=0
  while [ $up -lt 15 ] && [ $tries -lt 10 ]; do
    if /fs/mp/bin/slay -s 0 SS_SCM_IPC >/dev/null 2>&1; then          # exit status = number of processes found
      up=0; tries=$((tries+1))
      print "synemu3: SS_SCM_IPC is not running, start $tries" > /dev/console
      on -p 60 /apps/SS_SCM_IPC &
    else up=$((up+1)); fi
    sleep 2
  done
) &
'''
# Keep the interactive shell responsive behind the priority-10 startup queue.
# Limit this to the dedicated terminal. Commands inherit the shell's priority.
if feat.get('lite'):
    cc = cc.replace(b'on -t /dev/ser4 ', b'on -p 15 -t /dev/ser4 ', 1)
profile = b'''export PATH=/proc/boot:/bin:/sbin:/usr/bin:/usr/sbin:/apps:/fs/mp/bin:/fs/mp/usr/bin:/fs/mp/sbin:/fs/mp/usr/sbin
export LD_LIBRARY_PATH=/proc/boot:/lib:/lib/dll:/usr/lib:/apps/lib:/fs/mp/lib:/fs/mp/usr/lib
export TERM=dumb PS1='SYNC3# '
'''
cc = cc.replace(b'@G@', screen['graphics'].encode()).replace(b'@P@', b'%03o' % (9 if screen['panel'] == 8 else screen['panel']))
shim = here / 'src' / 'shim' / 'out'
adds = {}
if (shim / 'libscreen.so.1').exists() and '--no-shim' not in sys.argv:
    # HLE graphics: these shadow the PowerVR libscreen/libEGL/libGLESv2 in /usr/lib
    # because /proc/boot comes first in every LD_LIBRARY_PATH the boot script sets; for other programs
    # configure_console.sh (above) links the names in /usr/lib to them.
    for n in ('libscreen.so.1', 'libEGL.so.1', 'libGLESv2.so.1'):
        adds['proc/boot/' + n] = (shim / n).read_bytes()
    # the panel's size, behind the marker in libscreen.so.1 (src/shim/scr.h)
    lib = bytearray(adds['proc/boot/libscreen.so.1']); mark = struct.pack('<4I', 0x4e594553, 0x4c4e5055, 800, 480)
    if lib.count(mark) == 1: at = lib.index(mark); lib[at + 8:at + 16] = struct.pack('<2I', *screen['size'])
    elif screen['size'] != (800, 480): sys.exit('guest libraries too old for this screen type: build them again (src/shim/build.sh)')
    adds['proc/boot/libscreen.so.1'] = bytes(lib)
    # HLE video decode: libdce (IVA-HD over rpmsg) -> host decoder; libmemmgr (TILER) -> plain memory
    # GNSS: libagnss.so.1 stand-in feeds NAV_Manager the web UI position; libagnsT.so.1 = TI original (renamed)
    for n in ('libdce.so.1', 'libmemmgr.so.1', 'libtracelog.so', 'libagnss.so.1', 'libagnsT.so.1', 'synemu-files'):
        if (shim / n).exists():
            adds['proc/boot/' + n] = (shim / n).read_bytes()
    # Files page helper: a Windows package updated in place keeps its old src/shim/out; take it from prebuilt/
    pre = here / 'src' / 'shim' / 'prebuilt' / 'synemu-files'
    if 'proc/boot/synemu-files' not in adds and pre.exists():
        adds['proc/boot/synemu-files'] = pre.read_bytes()
elif '--no-shim' not in sys.argv:
    sys.exit(f'guest libraries missing in {shim}: run prepare.py (without them no program can draw)')
# Nav: emmc_grow.py puts every map / nav-voice image (QNX6 fs) in its own logical partition, type 183 = map
# (stock: /fs/images/map_*.img on /fs/sd/MAP), 184 = nav voice (voice_nav_*.img on /fs/Nuance). Same mount options.
mai = ifs_patch.read_file(buf, 'etc/mount_all_images.sh') + b'''
#### synemu3: map / nav voice partitions (emmc_grow.py)
for p in /dev/hd0t183 /dev/hd0t183.*; do
	[ -b $p ] && mount -b -r -t qnx6 -o snapshot=0,noatime $p /fs/sd/MAP
done
for p in /dev/hd0t184 /dev/hd0t184.*; do
	[ -b $p ] && mount -b -r -t qnx6 -o snapshot=0,noatime $p /fs/Nuance
done
'''
out = ifs_patch.patch(buf, {'etc/configure_console.sh': cc, 'root/.profile': profile,
                            'etc/mount_all_images.sh': mai}, adds)
# disp_rsrmgr probes the display over I2C (slaves 0x14/0x15, CPLD 0x18), which is not emulated, and
# then loops in DISPLAY_DISCONNECTED forever. Make the probe call (bl detect) report 8 = SDM8_SHARP (the 8" 800x480
# panel of the supported units; index in disp_rsrmgr's type-name table) so it
# goes straight to DISPLAY_CONNECTED. main() state machine; the call sits at 0x107ed8 in NU5T-14G381-AD and
# 0x108088 in -AE, so it is found by the instructions around it (branch targets left out).
def find_call(code, ctx):
    pat = b''.join((b'...' + re.escape(w[3:])) if w[3] in (0xea, 0xeb) else re.escape(w)
                   for w in (ctx[i:i + 4] for i in range(0, len(ctx), 4)))
    hits = [m.start() for m in re.finditer(pat, code, re.S)]
    if len(hits) != 1: raise SystemExit(f'disp_rsrmgr: display probe call found {len(hits)} times (unsupported firmware?)')
    return hits[0]
DETECT = bytes.fromhex('0010a0e3081022e5f0308de20c1023e510009de5301094e5'   # ... ldr r1,[r4,#0x30]
                       'b6faffeb'                                         # bl detect  <- patched
                       '0050a0e119efffeb00508de504008de50900a0e3')
at = find_call(ifs_patch.read_file(out, 'proc/boot/disp_rsrmgr'), DETECT) + 24
# 9 (SDM10_JDI, 10" 1280x800) was used up to v0.5: SS_RVC then laid out the camera picture for that panel (1040x605
# at 120,97), off-centre and cut on the 800x480 screen.
out = ifs_patch.poke(out, 'proc/boot/disp_rsrmgr', at, bytes([screen['panel'], 0, 0xa0, 0xe3]),   # mov r0, #panel
                     expect=bytes.fromhex('b6faffeb'))
# RAM size: startup-pasa-ford-sync3 init_raminfo() registers 0x80000000 + 1008 MB (or + 2032 MB when a bootloader tag
# says 2 GB). The emulated stack (GL/video HLE copies, Nav) does not fit in 1 GB: fordhmi ran out of memory
# (qBadAlloc -> abort) when the keyboard loaded all layouts. The single 2 GB range is not usable either: the boot
# stub (run.py) sits at 0xBFF00000 (the unused top of the first GB, inside startup's 1:1 map), and anything above 0xC0000000
# is not mapped 1:1 when startup's later SMCs vector there. So register two ranges and keep 0xBF000000-0xC0000000
# out of the system: 0x80000000 + 1008 MB and 0xC0000000 + 1008 MB (QEMU -m 2048).
#   init_raminfo after its printf:  mov r0,#0x80000000; mov r1,#0x3f000000; bl add_ram;
#                                   mov r0,#0xc0000000; mov r1,#0x3f000000; pop {r4,lr}; b add_ram
def arm_b(at, to, link): return (0xeb000000 if link else 0xea000000) | (((to - at - 8) >> 2) & 0xffffff)
ADD_RAM, RI = 0x801095c0, 0x80102840          # vaddr = file offset + 0x80100000 (startup header at 8 = paddr 0x80100008)
old_ri = b''.join(w.to_bytes(4, 'little') for w in (0xe5943000, 0xe3530001, 0x0a000003, 0xe3a00102, 0xe3a0147f,
                                                       0xe8bd4010, 0xea001b58))
new_ri = b''.join(w.to_bytes(4, 'little') for w in (
    0xe3a00102, 0xe3a0143f, arm_b(RI + 8, ADD_RAM, True),
    0xe3a00103, 0xe3a0143f, 0xe8bd4010, arm_b(RI + 24, ADD_RAM, False)))
o = RI - 0x80100000
assert out[o:o + 28] == old_ri, 'startup init_raminfo moved'
out = out[:o] + new_ri + out[o + 28:]
# Sound off: the boot script starts three io-audio and waits for each one's device (50 x 100 ms). Give "on" a program
# that does not exist and drop the waits; nothing else in the boot script depends on them.
if not feat['sound']:
    sc = ifs_patch.read_file(out, 'proc/boot/.script')
    ex = [m.start() for m in re.finditer(rb'\0io-audio\0', sc)]
    wt = [m.start() for m in re.finditer(rb'\x32\0/dev/snd/pcmC[012]D1p\0', sc)]
    if len(ex) != 3 or len(wt) != 3: raise SystemExit(f'boot script: io-audio found {len(ex)} times, its waits {len(wt)} times')
    for o in ex: out = ifs_patch.poke(out, 'proc/boot/.script', o + 1, b'no-audio', expect=b'io-audio')
    for o in wt: out = ifs_patch.poke(out, 'proc/boot/.script', o, b'\0', expect=b'\x32')
dst.parent.mkdir(exist_ok=True)
tmp = dst.with_name(dst.name + '.tmp'); tmp.write_bytes(out); tmp.replace(dst)
STAMP.write_text(build_id())
print(dst, len(out))

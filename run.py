#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Boot the SYNC 3 firmware on the emulated OMAP5432 board (QEMU). Normally started by ./start.sh.
serial0 (0x48020000, kernel log + /dev/ser1 root shell) -> unix socket out/shell.sock
serial1 (0x4806c000, /dev/ser3 Ford console)            -> out/logs/console.log
"""
import argparse, os, struct, subprocess, sys, time
from pathlib import Path
here = Path(__file__).resolve().parent
sys.path.insert(0, str(here))
import features, hostipc, i2c, ports
FEAT = features.load()
IMAGE = 0x80100000
# Boot stub: in 0xBF000000-0xC0000000, which startup keeps out of the system RAM (build_ifs.py init_raminfo)
# and maps 1:1. Keep in sync with OMAP5_STUB_VBAR in qemu/omap5-uevm.c.
STUB = 0xBFF00000
SETBITS = {0x52000088: 0xffffffff,  # ISS_CLKSTAT: camera subsystem clocks running (SS_RVC, the camera driver, exits otherwise)
           0x4A096804: 2, 0x4809A130: 0x26, 0x4A008F00: 0x100, 0x4A004400: 0x100,
           0x4A084C04: 2, 0x48070090: 1, 0x48072090: 1, 0x48060090: 1, 0x4807A090: 1, 0x4807C090: 1,
           0x4A00232C: 0x400,  # dvfsmgr-omap5 polls this (ABB/LDO ready)
           **({} if FEAT['bluetooth'] else {0x48066014: 0x60}),   # UART5 (Bluetooth) not modelled: LSR says THRE+TEMT
           0x4A009500: 0x700,  # CM_GFX_CLKSTCTRL clock activity (pvrsrv waits for 0x702)
}
# Read-as-zero bits: self-clearing soft-reset bits of GP timers (TIOCP_CFG bit 0)
CLRBITS = {a + 0x10: 1 for a in (0x48032000, 0x48034000, 0x48036000, 0x4803E000, 0x48086000, 0x48088000)}
ap = argparse.ArgumentParser()
ap.add_argument('--ifs', default=str(here / 'out' / 'QNX-IFS-emu'))
ap.add_argument('--disk', default=str(here / 'out' / 'emmc.qcow2'))   # overlay from tools/emmc_patch.py; --disk out/ford-emmc.raw for stock
ap.add_argument('--qemu', default=hostipc.exe(str(here), 'qemu-system-arm'))
ap.add_argument('--mem', default='2048')
ap.add_argument('--smp', default=os.environ.get('SYNC3_SMP', '1' if features.paced(FEAT) else '2'))   # OMAP5432 = 2x Cortex-A15; core 1 is released via AUX_CORE_BOOT (qemu/omap5-uevm.c)
ap.add_argument('--trace', action='store_true')
ap.add_argument('--fresh', action='store_true')    # throw guest writes away at exit (old behaviour: snapshot=on)
ap.add_argument('extra', nargs='*')
a = ap.parse_args()
if a.disk.endswith('emmc.qcow2'):
    if not os.path.exists(a.disk):
        subprocess.run([sys.executable, str(here / 'tools' / 'emmc_patch.py')], check=True)
    else:                                               # patches added since emmc.qcow2 was built: apply in place
        sys.path.insert(0, str(here / 'tools'))
        import emmc_patch
        stamp = here / 'out' / 'emmc.qcow2.patches'
        if not stamp.exists() or stamp.read_text().strip() != emmc_patch.patch_id():
            subprocess.run([sys.executable, str(here / 'tools' / 'emmc_patch.py'), '--update'], check=True)
out = here / 'out'; logs = out / 'logs'; logs.mkdir(parents=True, exist_ok=True)
if a.ifs.endswith('QNX-IFS-emu') and (out / 'fw' / 'QNX-IFS').exists():      # features or build_ifs.py changed
    subprocess.run([sys.executable, str(here / 'tools' / 'build_ifs.py'), '--if-needed'], check=True)
features.write(str(out / 'features.run'), FEAT)
sys.path.insert(0, str(here / 'tools'))
import camera                                               # reverse camera video for the ISS model (out/camera.uyvy)
try:
    if camera.needed(): camera.make()
except Exception as e: print(f'camera: {e}')
# Persistent unit state: guest writes (DPS / AsBuilt copy, settings, pairings, /fs/rwdata) go to out/state.qcow2 on
# top of the patched eMMC, like a real unit keeps them across ignition cycles. Without it every boot started blank and
# the VMCU's AsBuilt answer (~45 s in) reconfigured the running HMI -> fordhmi ViewManager::widgetLoaded race/crash.
# Delete out/state.qcow2 (web UI: factory reset) to start clean; it is rebuilt when emmc.qcow2 changes.
disk, snap = a.disk, ',snapshot=on'
# Nav: emmc_grow.py adds out/maps.qcow2 (64 GiB eMMC with map images) between emmc.qcow2 and the state overlay.
if a.disk.endswith('emmc.qcow2') and (out / 'maps.qcow2').exists(): a.disk = str(out / 'maps.qcow2')
if a.disk.endswith(('emmc.qcow2', 'maps.qcow2')) and not a.fresh:
    state = out / 'state.qcow2'; qimg = hostipc.exe(str(here), 'qemu-img')
    if state.exists() and (state.stat().st_mtime < os.path.getmtime(a.disk) or
                           os.path.abspath(a.disk) not in subprocess.run([qimg, 'info', str(state)], capture_output=True, text=True).stdout):
        state.unlink()                                  # base changed (rebuilt, or maps layer added) -> start clean
    if not state.exists():
        subprocess.run([qimg, 'create', '-q', '-f', 'qcow2', '-b', os.path.abspath(a.disk), '-F', 'qcow2', str(state)], check=True)
        # room for apps and mods: a new unit gets its /fs/images at the size chosen (features.py, tools/disk.py)
        sys.path.insert(0, str(here / 'tools')); import disk
        disk.forget()
        try:
            if disk.new_unit(features.images_gb(), str(state)): print(f'[run] /fs/images: {features.images_gb()} GB', flush=True)
        except Exception as e:
            disk.forget(str(state)); print(f"[run] /fs/images stays at 1 GB: {e}", flush=True)
        # A first boot cut short leaves the unit half set up: start.sh / synemu.py see this marker, follow the first
        # boot (firstboot.py) and start over with a clean unit if it goes wrong.
        (out / 'state.new').write_text('until the unit is set up (firstboot.py settle, or a graceful power-off); until then a hard stop discards state.qcow2\n')
    else:
        subprocess.run([qimg, 'check', '-q', '-r', 'leaks', str(state)])   # QEMU is killed, not shut down
    disk, snap = str(state), ''
    # The unit decides region and navigation at boot from its AsBuilt cache (DPS), which nothing fills in the
    # emulator: write it from config/asbuilt.json (tools/oidcache.py). Without it: region NA, no navigation.
    sys.path.insert(0, str(here / 'tools'))
    try:
        import oidcache
        if oidcache.seed(str(state)): print('[run] AsBuilt cache updated from config/asbuilt.json', flush=True)
    except Exception as e:
        print(f'[run] AsBuilt cache not updated: {e}', flush=True)
    if FEAT['navigation']:
        try:
            import emmc_grow
            if emmc_grow.seed_licence(str(state)): print('[run] map licence installed', flush=True)
        except Exception as e:
            print(f'[run] map licence not installed: {e}', flush=True)
def boot_stub(base, entry):
    """First code the CPU runs (loaded at STUB). The board has no secure monitor (EL3), so the SMC calls of the
    firmware's startup code trap as undefined instructions; the stub's vector table answers them with r0 = 0.
    It sets VBAR to its vectors and jumps to the boot image. QNX installs its own vectors later."""
    ret0 = [0xe3a00000, 0xe1b0f00e]                       # mov r0,#0 ; movs pc,lr (resume after the trapped insn)
    code = [0xe59f0008,                                    # 0x00 ldr r0, [pc, #8]   -> VBAR value at 0x10
            0xee0c0f10,                                    # 0x04 mcr p15, 0, r0, c12, c0, 0 (VBAR)
            0xe59ff004,                                    # 0x08 ldr pc, [pc, #4]   -> entry at 0x14
            0xe320f000,                                    # 0x0c nop
            base + 0x100, entry]                           # 0x10 VBAR, 0x14 entry
    vec = 0x100                                            # = OMAP5_STUB_VBAR in qemu/omap5-uevm.c (core 1)
    code += [0] * (vec // 4 - len(code))
    handler = vec + 0x20
    def b(at, to): return 0xea000000 | (((to - at - 8) >> 2) & 0xffffff)
    code += [0xeafffffe,                                   # reset: b .
             b(vec + 4, handler), b(vec + 8, handler),     # undefined (SMC), SVC
             0xe1b0f00e, 0xe1b0f00e, 0xe1b0f00e,           # prefetch / data abort, reserved: return
             0xe1b0f00e, 0xe1b0f00e]                       # IRQ, FIQ: return
    code += ret0
    return struct.pack('<%dI' % len(code), *code).ljust(512, b'\0')
(out / 'stub.bin').write_bytes(boot_stub(STUB, IMAGE))
for n in ('shell', 'vmcu', 'shell2', 'monitor', 'files', 'pad'): hostipc.clear(n)
env = dict(os.environ, OMAP5_SETBITS=','.join(f'{k:#x}={v:#x}' for k, v in SETBITS.items()),
           OMAP5_CLRBITS=','.join(f'{k:#x}={v:#x}' for k, v in CLRBITS.items()),
           OMAP5_GLSOCK=os.environ.get('OMAP5_GLSOCK', hostipc.env_addr('glbridge')),
           OMAP5_WLSOCK=os.environ.get('OMAP5_WLSOCK', hostipc.env_addr('wifi')),      # WiLink stand-in (wilink.py)
           # I2C slave presets (bus:addr:reg=val): DS90UB925 SERDES on I2C3 @0x15, reg 0x0C General Status:
           # bit0 link detect, bit2 PCLK detect -> display link up. ADV7281 video decoder (reverse camera) on I2C4
           # @0x20: reg 0x10 Status 1 = IN_LOCK | FSC_LOCK, reg 0x13 Status 3 = 0x60; SS_RVC (RVC_Camera_IsVideoLocked) wants
           # these, otherwise the HMI says the camera is unavailable.
           OMAP5_I2C_PRESET=os.environ.get('OMAP5_I2C_PRESET', '3:15:0c=05,4:20:10=05,4:20:13=60'))
try: i2c_chips = i2c.claims(i2c.load())
except Exception as e: i2c_chips = ''; print(f'[run] config/i2c.json: {e}: the built-in chips are used', flush=True)
if i2c_chips: env['OMAP5_I2C_PLUGIN'] = i2c_chips           # chips in Python (i2c.py)
else: (out / 'i2c_state.json').unlink(missing_ok=True)      # from an earlier start, for the I2C page
if not FEAT['wifi']: env.pop('OMAP5_WLSOCK')                # no chip model: the board then answers without looking for it
if a.trace: env['OMAP5_TRACE'] = '1'
if (out / 'camera.uyvy').exists(): env.setdefault('OMAP5_CAMERA', str(out / 'camera.uyvy'))
net_help = subprocess.run([a.qemu, '-M', 'none', '-netdev', 'help'], capture_output=True, text=True, check=False)
netdevs = (net_help.stdout + net_help.stderr).split()
wifi_network = []
if not FEAT['wifi']: print('[run] Wi-Fi is switched off', flush=True)
elif 'user' in netdevs and 'stream' in netdevs:
    hostipc.clear('wifi-net')
    wifi_network = [
        '-netdev', 'user,id=wifi-uplink,ipv6=off' + ports.netdev(),
        '-netdev', f'stream,id=wifi-frames,server=on,{hostipc.qemu_stream("wifi-net")}',
        '-netdev', 'hubport,id=wifi-hub-uplink,hubid=97,netdev=wifi-uplink',
        '-netdev', 'hubport,id=wifi-hub-frames,hubid=97,netdev=wifi-frames',
    ]
else:
    print('[run] Wi-Fi internet access requires the QEMU build from ./install.sh', flush=True)
# Sound: the unit's McBSP streams play through the host's audio system (qemu/build.sh enables it). SYNEMU_AUDIO
# overrides the -audiodev driver and options, e.g. "none" (no sound, same timing) or "wav,path=out/unit.wav".
audio_help = subprocess.run([a.qemu, '-audiodev', 'help'], capture_output=True, text=True, check=False).stdout.split()
audio_dev = 'none' if not FEAT['sound'] else os.environ.get('SYNEMU_AUDIO') or next((d for d in ('coreaudio', 'dsound', 'pa', 'pipewire', 'alsa')
                                                    if d in audio_help), 'none')
if sys.platform.startswith('linux') and audio_dev != 'none' and not os.environ.get('SYNEMU_AUDIO'):
    # QEMU does not start when it finds no sound server (a server, a container, a login over SSH): try it
    try: probe = subprocess.run([a.qemu, '-M', 'none', '-display', 'none', '-audiodev', f'{audio_dev},id=snd0', '-monitor', 'stdio'],
                                input='quit\n', capture_output=True, text=True, timeout=10, check=False)
    except subprocess.TimeoutExpired: probe = None
    if probe and probe.returncode:
        print(f'[run] no sound: {(probe.stderr.strip().splitlines() or ["no sound server"])[-1]}', flush=True); audio_dev = 'none'
if not FEAT['sound']: print('[run] sound is switched off', flush=True)
elif not any(d in audio_help for d in ('coreaudio', 'dsound', 'pa', 'pipewire', 'alsa')) and not os.environ.get('SYNEMU_AUDIO'):
    print('[run] no sound output: rebuild QEMU with ./install.sh to enable it', flush=True)
if os.environ.get('SYNEMU_MIC') == '0':      # the unit's microphone (voice commands, calls) records silence
    env['OMAP5_AUDIO_NOMIC'] = '1'
# Keep virtual timer delivery regular on Windows hosts where the IPC worker falls behind.
# The gamepad needs a QEMU built from this checkout's patch (install.sh). It is not plugged at start: SYNC shows
# "This USB device is not supported" for it. web/server.py plugs it while the Unit page drives it from the keyboard.
dev_help = subprocess.run([a.qemu, '-device', 'help'], capture_output=True).stdout
pad_ok = b'synemu-pad' in dev_help
(out / 'pad_ok').write_text('1' if pad_ok else '0')
(out / 'usbhost_ok').write_text('1' if b'"usb-host"' in dev_help else '0')   # phone passthrough (libusb build)
accel = ['-accel', 'tcg,thread=multi']
if features.paced(FEAT):
    # Lite gives the guest twice as many instructions per tick as the legacy Windows override.
    shift = 2 if FEAT.get('lite') else 3
    accel = ['-accel', 'tcg,thread=single', '-icount', f'shift={shift},sleep=on']
# Deliver small key echoes immediately on the Windows terminal socket.
shell2 = hostipc.qemu_addr('shell2') + (',nodelay=on' if hostipc.WINDOWS and FEAT.get('lite') else '')
cmd = [a.qemu, '-M', 'omap5-uevm', '-m', a.mem, '-smp', a.smp, *accel,
       '-cpu', 'cortex-a15,cntfrq=6144000,has_el3=off,has_el2=off',
       '-display', 'none', '-monitor', hostipc.qemu_monitor(), '-nic', 'none', '-no-reboot',
       '-chardev', f'socket,id=s0,{hostipc.qemu_addr("shell")},server=on,wait=off,logfile={logs/"shell.log"}', '-serial', 'chardev:s0',
       '-serial', f'file:{logs/"console.log"}',
       '-chardev', f'socket,id=vmcu,{hostipc.qemu_addr("vmcu")},server=on,wait=off,logfile={logs/"uart1.log"}', '-serial', 'chardev:vmcu', '-chardev', f'socket,id=s4,{shell2},server=on,wait=off,logfile={logs/"shell2.log"}', '-serial', 'chardev:s4',
       # UART5: the Bluetooth chip (bluetooth.py)
       *(['-chardev', f'socket,id=bt,{hostipc.qemu_addr("bt")},server=on,wait=off', '-serial', 'chardev:bt'] if FEAT['bluetooth'] else []),
       *(['-chardev', f'socket,id=i2c,{hostipc.qemu_addr("i2c")},reconnect-ms=1000'] if i2c_chips else []),
       # file pipe of the board model (web file manager, /proc/boot/synemu-files in the unit)
       '-chardev', f'socket,id=files,{hostipc.qemu_addr("files")},server=on,wait=off',
       # gamepad the Unit page drives from the keyboard (web/server.py moves it out of the one USB port for the stick)
       '-chardev', f'socket,id=pad,{hostipc.qemu_addr("pad")},server=on,wait=off',
       '-device', f'loader,file={a.ifs},addr={IMAGE:#x},force-raw=on',
       '-device', f'loader,file={out/"stub.bin"},addr={STUB:#x},force-raw=on',
       '-device', f'loader,addr={STUB:#x},cpu-num=0',
       '-drive', f'if=sd,format={"qcow2" if disk.endswith(".qcow2") else "raw"},file={disk}{snap}'] + wifi_network + ['-audiodev', f'{audio_dev},id=snd0'] + a.extra
print(' '.join(cmd), flush=True)
def ask(line):
    """a monitor command's answer, or why there is none"""
    b = b''
    try:
        with hostipc.connect('monitor', 5) as s:
            s.sendall(line.encode() + b'\n')
            while b.count(b'(qemu)') < 2:
                d = s.recv(65536)
                if not d: break
                b += d
    except OSError as e: b += repr(e).encode()
    return b.decode(errors='replace')
def work(p):
    """(CPU seconds used, bytes read) by a child process so far (Windows)"""
    import ctypes
    c = (ctypes.c_uint64 * 10)(); k = ctypes.windll.kernel32; h = ctypes.c_void_p(int(p._handle))
    at = [ctypes.c_void_p(ctypes.addressof(c) + 8 * i) for i in range(5)]
    k.GetProcessTimes(h, *at[:4]); k.GetProcessIoCounters(h, at[4])
    return (c[2] + c[3]) / 1e7, c[7]
def run_watched(tries=3, still=60, idle=0.25):
    """Run QEMU and wait for it (Windows has no exec). Until the first message on the car link a booting unit keeps more
    than one CPU busy, however slow the PC is, except while it waits for its disk: with another program using the PC's
    hard disk, that message came after 70 to 100 s instead of 20, the unit idle for most of it. Once nothing happened
    for 15 minutes, and then it went on (cause not known). So if, after the unit's first output, QEMU has used less
    than `idle` CPUs and read less than 1 MB for `still` seconds, note what it was doing (out/logs/stalled-start.log)
    and, if that did not wake the unit, start QEMU again."""
    link = logs / 'uart1.log'                                # raw bytes from the unit's side of the car link
    shell = logs / 'shell.log'                               # its first output: from there on it is watched
    for n in range(1, tries + 1):
        for f in (link, shell):                             # QEMU makes them anew
            try: f.unlink()
            except OSError: pass
        p = subprocess.Popen(cmd, env=env); done = []
        while p.poll() is None and not (link.exists() and link.stat().st_size):
            time.sleep(1)
            if done or (shell.exists() and shell.stat().st_size): done.append(work(p))
            if len(done) <= still: continue
            (c0, r0), (c1, r1) = done[-1 - still], done[-1]
            if c1 - c0 > idle * still or r1 - r0 > 1e6: continue
            print('[run] the unit stands still', flush=True)
            with open(logs / 'stalled-start.log', 'a') as f:
                f.write(time.strftime('%Y-%m-%d %H:%M:%S') + f' standing still for {still} s\n' + '\n'.join(
                    ask(c) for c in ('info status', 'info registers -a', 'info registers -a', 'info irq')) + '\n')
            time.sleep(10)
            if work(p)[0] - c1 > 5 or n == tries: done = [work(p)]; continue
            print(f'[run] starting QEMU again (try {n + 1} of {tries})', flush=True)
            ask('quit')
            try: p.wait(10)
            except subprocess.TimeoutExpired: p.kill(); p.wait()
            break
        else: return p.wait()
if hostipc.WINDOWS: sys.exit(run_watched())
os.execvpe(cmd[0], cmd, env)

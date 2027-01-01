#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""synemu.py: one entry point for every OS (the Windows package's synemu.bat runs it).
  synemu.py [FIRMWARE.tar.gz]   prepare on first use, start the unit and the web interface, open the browser;
                                Ctrl+C stops everything (gracefully)
  synemu.py start [vmcu args]   (re)start the unit only (glhost, wilink.py, i2c.py, run.py, vmcu.py)
  synemu.py stop [--hard]       shut the unit down (graceful unless --hard or the VMCU link is down) and end the
                                web server
On macOS/Linux start.sh / stop.sh / web.sh do the same with shell tools."""
import json, os, signal, subprocess, sys, time, webbrowser
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import features, firstboot, hostipc, i2c
OUT = os.path.join(ROOT, 'out')
PIDS = os.path.join(OUT, 'pids.json')
PY = sys.executable
PORT = int(os.environ.get('SYNEMU_WEB_PORT', '8333'))


def alive(pid):
    if hostipc.WINDOWS:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h: return False
        code = ctypes.c_ulong()
        ok = k.GetExitCodeProcess(h, ctypes.byref(code)); k.CloseHandle(h)
        return bool(ok) and code.value == 259            # STILL_ACTIVE
    try: os.kill(pid, 0); return True
    except OSError: return False


def pids():
    try: return json.load(open(PIDS))
    except (OSError, ValueError): return {}


def spawn(name, cmd, env=None, log=None):
    log = open(log or os.path.join(OUT, 'logs', name + '.log'), 'ab')
    kw = dict(creationflags=0x08000200) if hostipc.WINDOWS else dict(start_new_session=True)  # no window, own group
    p = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **kw)
    d = pids(); d[name] = p.pid; json.dump(d, open(PIDS, 'w'))
    return p


def kill(pid):
    if hostipc.WINDOWS: subprocess.run(['taskkill', '/T', '/F', '/PID', str(pid)], capture_output=True)
    else:
        try: os.kill(pid, signal.SIGTERM)
        except OSError: pass


def discard_new(hard):
    """A new unit (run.py wrote out/state.new) keeps its state only once it has run for a while (firstboot.py settle) or
    has powered off gracefully: a first boot cut short leaves /fs/rwdata half set up, and the unit then stays black at
    every later start."""
    new = os.path.join(OUT, 'state.new')
    if not os.path.exists(new): return
    if hard:
        try: os.remove(os.path.join(OUT, 'state.qcow2')); print('first boot was cut short: the next start begins anew')
        except OSError: pass
    os.remove(new)


def quit_qemu(pid):
    """Have QEMU end by itself. Killed, it loses disk metadata it still holds in memory, and the unit finds a damaged
    file system at its next start. Its monitor serves one client at a time: try for a while."""
    t0 = time.time(); asked = False
    while alive(pid) and time.time() - t0 < 20:
        if not asked:
            try:
                with hostipc.connect('monitor', 2) as s:
                    s.sendall(b'quit\n'); asked = True
                    while s.recv(4096): pass                  # closing early could drop the command
            except OSError: pass
        time.sleep(0.5)
    return not alive(pid)


def stop(hard=False, web=False):
    """shut the unit down; web=True also ends the web server (sync3-stop.bat, Ctrl+C). A restart from the web
    interface (start) keeps it running."""
    d = pids()
    up = lambda n: n in d and alive(d[n])
    if up('firstboot') and d['firstboot'] != os.getpid(): kill(d['firstboot']); firstboot.say()     # ours is no longer wanted
    if not hard and up('vmcu') and up('qemu'):
        for _ in range(30):                      # the link drops for a few seconds now and then: wait up to a minute
            try:
                s = json.load(open(os.path.join(OUT, 'can_state.json')))
                link = bool(s.get('link')) and time.time() - s.get('last_rx', 0) < 10
            except (OSError, ValueError): link = False
            if link: break
            time.sleep(2)
        state = open(os.path.join(OUT, 'vmcu_power')).read().strip() if os.path.exists(os.path.join(OUT, 'vmcu_power')) else ''
        if not link: print('VMCU link is down: the unit cannot be asked to shut down, hard stop')
        elif state != 'off':
            print(f'shutting down the unit (state: {state or "unknown"})')
            open(os.path.join(OUT, 'vmcu_cmd'), 'w').write('shutdown')
            # Allow the paced VMCU's 1200 s fallback and time for QEMU to exit.
            t0 = time.time()
            limit = int(os.environ.get('STOP_TIMEOUT', '1230' if features.paced(features.running()) else '300'))
            off_at = None
            while up('qemu') and time.time() - t0 < limit:
                # the VMCU says off once the unit has shut down; QEMU then quits (if its monitor took the 'quit')
                try: off = open(os.path.join(OUT, 'vmcu_power')).read().strip() == 'off'
                except OSError: off = False
                off_at = (off_at or time.time()) if off else None
                if off_at and time.time() - off_at > 15: break
                time.sleep(2)
            done = off_at or not up('qemu')
            print(f'unit powered off after {int(time.time() - t0)}s' if done else 'no power-off: hard stop')
            if done: discard_new(False)
    if up('qemu'): quit_qemu(d['qemu'])
    for n in ('qemu', 'glhost', 'vmcu', 'wilink', 'bluetooth', 'i2c') + (('web',) if web else ()):
        if up(n):
            if hostipc.WINDOWS:                          # with its children (run.py waits for QEMU there)
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(d[n])], capture_output=True)
            else:
                try: os.kill(d[n], signal.SIGTERM)
                except OSError: pass
    discard_new(True)
    left = {k: v for k, v in d.items() if (k == 'web' and not web or v == os.getpid()) and alive(v)}
    json.dump(left, open(PIDS, 'w'))
    time.sleep(1)
    print('stopped')


def start(vmcu_args):
    if not (os.path.exists(os.path.join(OUT, 'QNX-IFS-emu')) and os.path.exists(os.path.join(OUT, 'ford-emmc.raw'))):
        sys.exit('not prepared yet: run synemu.py with the firmware package')
    os.makedirs(os.path.join(OUT, 'logs'), exist_ok=True); os.makedirs(os.path.join(OUT, 'glctl'), exist_ok=True)
    stop(hard=bool(os.environ.get('BOOT_HARD')))
    hostipc.clear('glbridge')
    new_unit = not os.path.exists(os.path.join(OUT, 'state.qcow2')) or os.path.exists(os.path.join(OUT, 'state.new'))
    try: logpos = os.path.getsize(os.path.join(OUT, 'logs', 'glhost.log'))
    except OSError: logpos = 0
    firstboot.LOGPOS = logpos
    # Linux without a display: glhost.sh starts a virtual X server (Xvfb) for it
    headless = sys.platform.startswith('linux') and not os.environ.get('DISPLAY')
    spawn('glhost', ['bash', os.path.join(ROOT, 'glhost.sh')] if headless else [hostipc.exe(ROOT, 'glhost')], dict(os.environ, GLHOST_SOCK=hostipc.env_addr('glbridge'),
          GLHOST_FRAME=os.path.join(OUT, 'glctl', 'frame.bin'), GLHOST_CTL=os.path.join(OUT, 'glctl'),
          GLHOST_W='800', GLHOST_H='480'))
    if features.load()['wifi']:
        spawn('wilink', [PY, '-u', os.path.join(ROOT, 'wilink.py')] + (['--trace'] if os.environ.get('WILINK_TRACE') else []))
    if features.load()['bluetooth']: spawn('bluetooth', [PY, '-u', os.path.join(ROOT, 'bluetooth.py')])
    if os.path.exists(i2c.FILE): spawn('i2c', [PY, '-u', os.path.join(ROOT, 'i2c.py')])
    time.sleep(2)
    spawn('qemu', [PY, '-I', os.path.join(ROOT, 'run.py')], log=os.path.join(OUT, 'qemu.out'))
    time.sleep(1)
    spawn('vmcu', [PY, '-u', os.path.join(ROOT, 'vmcu.py')] + vmcu_args)
    print('started')
    if new_unit and not os.environ.get('SYNEMU_NO_FIRSTBOOT'):
        print('New unit: its first start takes longer. The web interface shows when it is ready.')
        spawn('firstboot', [PY, '-u', os.path.abspath(__file__), 'firstboot'] + vmcu_args,
              dict(os.environ, FIRSTBOOT_LOGPOS=str(logpos)))


def first_boot(vmcu_args):
    """follow a new unit's first boot (firstboot.py says how and why; start.sh does the same)"""
    os.environ['SYNEMU_NO_FIRSTBOOT'] = '1'                  # the starts below are followed here
    for n in (1, 2, 3):
        firstboot.say(f'setting up the new unit (try {n} of 3); its screen appears when it is done')
        t0 = time.time(); r = firstboot.setup()
        if r != firstboot.FAILED:
            firstboot.say()
            if r == firstboot.DONE: print('the unit is ready', flush=True); firstboot.settle(time.time() - t0)
            return
        stop(hard=True)                                      # discards the state of a new unit
        if n < 3: start(vmcu_args)
    firstboot.say('The unit could not be set up (3 tries). It is off and unchanged; start it to try again. '
                  'Logs: ' + os.path.join(OUT, 'logs'))


def main():
    a = sys.argv[1:]
    if not os.path.exists(features.FILE) and not (a and a[0] in ('start', 'firstboot', 'stop')): features.menu()
    if a[:1] == ['start']: return start(a[1:])
    if a[:1] == ['firstboot']: return first_boot(a[1:])
    if a[:1] == ['stop']: return stop('--hard' in a, web=True)
    if not all(os.path.exists(os.path.join(OUT, f)) for f in ('QNX-IFS-emu', 'emmc.qcow2', 'ford-emmc.raw')):
        sys.path.insert(0, ROOT); from prepare import FIRMWARES
        print('First start: the unit is built from a SYNC 3 firmware package. Supported (APIM software):')
        for p, f in FIRMWARES.items():
            print(f'  {p}  {f["version"]}  https://cyanlabs.net/fhub/sync3/sw-db/?ivsu={p}')
        fw = a[0] if a else input('Firmware package (.tar.gz; drag the file here and press Enter): ').strip().strip('"')
        if subprocess.run([PY, os.path.join(ROOT, 'prepare.py'), fw]).returncode:
            sys.exit('Preparing the unit failed (see above). Nothing was started.')
    media = os.path.join(ROOT, 'media')
    if not any(f.endswith(('.wav', '.mp3', '.ogg')) for f in (os.listdir(media) if os.path.isdir(media) else [])):
        subprocess.run([PY, os.path.join(ROOT, 'tools', 'demo_tunes.py')])
    start([])
    time.sleep(4)
    if not alive(pids().get('qemu', 0)):                     # otherwise the window just stays black
        with open(os.path.join(OUT, 'qemu.out'), errors='replace') as f: why = f.read().strip().splitlines()[-1:]
        stop(hard=True)
        sys.exit('\nQEMU did not start: ' + ''.join(why) + '\n' + (
            'Not enough free memory. Close other programs (or restart the PC) and start again.'
            if 'memory' in ''.join(why) or 'allocate' in ''.join(why) else 'Log: ' + os.path.join(OUT, 'qemu.out')))
    web = spawn('web', [PY, '-I', os.path.join(ROOT, 'web', 'server.py'), '--port', str(PORT)])
    time.sleep(1.5)
    webbrowser.open(f'http://127.0.0.1:{PORT}/')
    print(f'web interface: http://127.0.0.1:{PORT}/  (Ctrl+C here stops the unit)')
    try:
        web.wait()
    except KeyboardInterrupt:
        pass
    stop(web=True)


if __name__ == '__main__':
    main()

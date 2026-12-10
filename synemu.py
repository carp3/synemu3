#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""synemu.py: one entry point for every OS (the Windows package's synemu.bat runs it).
  synemu.py [FIRMWARE.tar.gz]   prepare on first use, start the unit and the web interface, open the browser;
                                Ctrl+C stops everything (gracefully)
  synemu.py start [vmcu args]   (re)start the unit only (glhost, wilink.py, run.py, vmcu.py)
  synemu.py stop [--hard]       shut the unit down (graceful unless --hard or the VMCU link is down) and end the
                                web server
On macOS/Linux start.sh / stop.sh / web.sh do the same with shell tools."""
import json, os, signal, subprocess, sys, time, webbrowser
ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
import hostipc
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


def stop(hard=False, web=False):
    """shut the unit down; web=True also ends the web server (sync3-stop.bat, Ctrl+C). A restart from the web
    interface (start) keeps it running."""
    d = pids()
    up = lambda n: n in d and alive(d[n])
    if not hard and up('vmcu') and up('qemu'):
        try:
            s = json.load(open(os.path.join(OUT, 'can_state.json')))
            link = bool(s.get('link')) and time.time() - s.get('last_rx', 0) < 10
        except (OSError, ValueError): link = False
        state = open(os.path.join(OUT, 'vmcu_power')).read().strip() if os.path.exists(os.path.join(OUT, 'vmcu_power')) else ''
        if not link: print('VMCU link is down: the unit cannot be asked to shut down, hard stop')
        elif state != 'off':
            print(f'shutting down the unit (state: {state or "unknown"})')
            open(os.path.join(OUT, 'vmcu_cmd'), 'w').write('shutdown')
            t0 = time.time(); limit = int(os.environ.get('STOP_TIMEOUT', '300'))
            while up('qemu') and time.time() - t0 < limit: time.sleep(2)
            print('no power-off: hard stop' if up('qemu') else f'unit powered off after {int(time.time() - t0)}s')
    for n in ('qemu', 'glhost', 'vmcu', 'wilink') + (('web',) if web else ()):
        if up(n):
            if hostipc.WINDOWS:                          # with its children (run.py waits for QEMU there)
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(d[n])], capture_output=True)
            else:
                try: os.kill(d[n], signal.SIGTERM)
                except OSError: pass
    left = {k: v for k, v in d.items() if k == 'web' and not web and alive(v)}
    json.dump(left, open(PIDS, 'w'))
    time.sleep(1)
    print('stopped')


def start(vmcu_args):
    if not (os.path.exists(os.path.join(OUT, 'QNX-IFS-emu')) and os.path.exists(os.path.join(OUT, 'ford-emmc.raw'))):
        sys.exit('not prepared yet: run synemu.py with the firmware package')
    os.makedirs(os.path.join(OUT, 'logs'), exist_ok=True); os.makedirs(os.path.join(OUT, 'glctl'), exist_ok=True)
    stop(hard=bool(os.environ.get('BOOT_HARD')))
    hostipc.clear('glbridge')
    spawn('glhost', [hostipc.exe(ROOT, 'glhost')], dict(os.environ, GLHOST_SOCK=hostipc.env_addr('glbridge'),
          GLHOST_FRAME=os.path.join(OUT, 'glctl', 'frame.bin'), GLHOST_CTL=os.path.join(OUT, 'glctl'),
          GLHOST_W='800', GLHOST_H='480'))
    spawn('wilink', [PY, '-u', os.path.join(ROOT, 'wilink.py')] + (['--trace'] if os.environ.get('WILINK_TRACE') else []))
    time.sleep(2)
    spawn('qemu', [PY, '-I', os.path.join(ROOT, 'run.py')], log=os.path.join(OUT, 'qemu.out'))
    time.sleep(1)
    spawn('vmcu', [PY, '-u', os.path.join(ROOT, 'vmcu.py')] + vmcu_args)
    print('started')


def main():
    a = sys.argv[1:]
    if a[:1] == ['start']: return start(a[1:])
    if a[:1] == ['stop']: return stop('--hard' in a, web=True)
    if not os.path.exists(os.path.join(OUT, 'QNX-IFS-emu')):
        fw = a[0] if a else input('Firmware package (.tar.gz, drag the file here and press Enter): ').strip().strip('"')
        subprocess.run([PY, os.path.join(ROOT, 'prepare.py'), fw], check=True)
    media = os.path.join(ROOT, 'media')
    if not any(f.endswith(('.wav', '.mp3', '.ogg')) for f in (os.listdir(media) if os.path.isdir(media) else [])):
        subprocess.run([PY, os.path.join(ROOT, 'tools', 'demo_tunes.py')])
    start([])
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

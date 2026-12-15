#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""fmods.py: put the FMods USB installer daemon (and FMods Tools) on the emulated unit.

The FMods packages are not part of synemu3: the user downloads them from https://syncdb.fmods.net and picks them on
the web interface's Mods page. This module only checks them and copies what is needed:

FMods Installer (basic/Daemon): accepted only with the MD5 the site publishes. Of it, only the daemon script
    SyncMyRide/DAEMON.tar.gz:usb_installer.sh is used. It is written straight to /fs/mp/scripts through the root
    shell and started from startup_gf.sh, as the package's own post_script.sh does it on a car (which needs a
    jailbroken unit, a USB stick and the updater). After a restart the daemon runs SyncMyMod/autoinstall.sh from every
    USB stick the unit mounts: FMods Tools and other mods install that way.
FMods Tools: not pinned (it gets updates); it must have SyncMyMod/autoinstall.sh. The web server plugs it in as a USB
    stick once the daemon runs, waits until its script has finished and ejects the stick. The script then asks for a
    reboot, which vmcu.py carries out as a power cycle (the web server restarts the unit itself if none comes).
"""
import hashlib, io, os, re, subprocess, sys, tarfile, threading, time, zipfile

HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
DAEMON_MD5 = 'c15569cba02e9155c407a339471e77fa'          # FMods Installer zip as published on syncdb.fmods.net
DAEMON = '/fs/mp/scripts/usb_installer.sh'
STARTUP = '/fs/mp/scripts/startup_gf.sh'                  # run by the unit at every start
MARK = '# DC_USB_INSTALLER'                               # the line post_script.sh adds: either install sees the other
TOOLS_MARK = '/fs/rwdata/dev/mods_tools.txt'              # FMods Tools writes its MODNAME here when it is done
# (after copying its files; /fs/images/fmods_apps_data only appears at the next start, made by its launcher)
TOOLS_SCRIPT = 'SyncMyMod/autoinstall.sh'
# The line after the daemon's start line keeps its process ID, so a check is one lookup in /proc. `pidin ar` (every
# process with its arguments) took 1-2 minutes on a slow Windows PC, longer than the checks could wait.
PIDF = '/fs/tmpfs/usb_installer.pid'
PATH = 'export PATH=$PATH:/fs/mp/bin:/fs/mp/usr/bin:/fs/mp/sbin:/fs/mp/usr/sbin'
# One shell client at a time: the unit runs every command it is sent, also those of a client that gave up waiting, so
# overlapping or abandoned checks queue up in it (on a slow PC a status check then takes minutes).
SHELL = threading.Lock()


def md5(path):
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''): h.update(b)
    return h.hexdigest()


def daemon_script(path):
    """the daemon script from the FMods Installer zip; ValueError if it is not that exact zip"""
    if md5(path) != DAEMON_MD5:
        raise ValueError('This is not the FMods Installer zip from syncdb.fmods.net (its MD5 must be '
                         f'{DAEMON_MD5}). Download it again from the FMods Installer page.')
    try:
        with zipfile.ZipFile(path) as z: tgz = z.read('SyncMyRide/DAEMON.tar.gz')
        with tarfile.open(fileobj=io.BytesIO(tgz)) as t: return t.extractfile('usb_installer.sh').read()
    except (KeyError, OSError, zipfile.BadZipFile, tarfile.TarError, AttributeError) as e:
        raise ValueError(f'The FMods Installer zip could not be read ({e}).')


def tools_info(path):
    """{'name', 'version', 'modname'} of an FMods Tools zip; ValueError if it is not one"""
    try:
        with zipfile.ZipFile(path) as z: s = z.read(TOOLS_SCRIPT).decode('latin1')
    except (KeyError, zipfile.BadZipFile, OSError):
        raise ValueError(f'This is not an FMods Tools zip (it has no {TOOLS_SCRIPT}).')
    v = {k: (re.search(rf'^\s*{k}="([^"]*)"', s, re.M) or [None, ''])[1] for k in ('FANCYNAME', 'VERSION', 'MODNAME')}
    if not v['MODNAME'].startswith('FMODS_TOOLS'):
        raise ValueError('This zip is not FMods Tools. Install other mods with the USB stick on the Unit page.')
    return {'name': v['FANCYNAME'] or 'FMods Tools', 'version': v['VERSION'], 'modname': v['MODNAME']}


HOOK = {'take': None, 'give': None}   # web/server.py: its Terminal page shares the shell port (Term)

# Seconds a command may take. On a slow Windows PC (an i7 from 2012) one took 15-60 s while the unit was busy.
SLOW = 240 if os.name == 'nt' else 60

def guest(*cmds, timeout=SLOW, wait=True):
    """run commands in the unit's root shell (sh.py); their output. OSError if the shell does not answer
    (or, with wait=False, if another call is using it)."""
    if not SHELL.acquire(blocking=wait): raise OSError('the unit\'s shell is busy')
    try:
        if HOOK['take'] and not HOOK['take'](wait): raise OSError('the unit\'s shell is busy')   # the Terminal page
        try: return _guest(cmds, timeout)
        finally:
            if HOOK['give']: HOOK['give']()
    finally: SHELL.release()

def _guest(cmds, timeout):
    try:
        r = subprocess.run([sys.executable, os.path.join(ROOT, 'sh.py'), PATH, *cmds], capture_output=True,
                           text=True, timeout=timeout * (len(cmds) + 1) + 30, cwd=ROOT,
                           env=dict(os.environ, SH_TIMEOUT=str(timeout)))
    except subprocess.TimeoutExpired:
        raise OSError('the unit\'s shell does not answer')
    if r.returncode or '[timeout]' in r.stdout:
        raise OSError('the unit\'s shell does not answer')
    return r.stdout


def installed_files(files):
    """installed(), read through the Files helper (tools/qfiles.py Client): milliseconds, and the shell stays free.
    None if the helper cannot say (an older unit, or a daemon started without the PID line)."""
    import io
    def text(path):
        b = io.BytesIO()
        try: files.read(path, b)
        except OSError as e:
            if 'No such' in str(e): return None
            raise
        return b.getvalue().decode('latin-1')
    try:
        files.ping(timeout=5)                             # a unit without the helper: fall back at once
        startup = text(STARTUP) or ''
        daemon = text(DAEMON) is not None and re.search('^' + re.escape(DAEMON) + ' &', startup, re.M) is not None
        if daemon and PIDF not in startup: return None
        running = False
        pid = (text(PIDF) or '').strip()
        if pid.isdigit():
            try: files.stat('/proc/' + pid); running = True
            except OSError as e:
                if 'No such' not in str(e): raise
        tools = (text(TOOLS_MARK) or '').split()
    except OSError:
        return None
    return {'daemon': daemon, 'running': running, 'tools': tools[0] if tools else ''}


def installed(wait=True):
    """what is on the unit: {'daemon': bool, 'running': bool, 'tools': MODNAME or ''}"""
    out = guest(f'[ -f {DAEMON} ] && grep -q "^{DAEMON} &" {STARTUP} && echo @DAEMON; '
                f'if grep -q {PIDF} {STARTUP}; then [ -f {PIDF} ] && [ -d /proc/$(cat {PIDF}) ] && echo @RUNNING; '
                f'elif [ -f {DAEMON} ]; then pidin ar | grep -q "[u]sb_installer.sh" && echo @RUNNING; fi; '
                f'echo "@TOOLS $(cat {TOOLS_MARK} 2>/dev/null)"', wait=wait)
    tools = re.search(r'^@TOOLS ?(\S*)', out, re.M)
    return {'daemon': bool(re.search('^@DAEMON', out, re.M)), 'running': bool(re.search('^@RUNNING', out, re.M)),
            'tools': tools[1] if tools else ''}


def install_daemon(data):
    """write the daemon to /fs/mp/scripts and start it from startup_gf.sh (it runs from the next start)"""
    tmp = DAEMON + '.new'
    cmds = ['mount -uw /fs/mp', f': > {tmp}']
    for i in range(0, len(data), 120):                   # octal escapes: any byte survives the serial shell
        cmds.append("printf '" + ''.join('\\%03o' % b for b in data[i:i + 120]) + f"' >> {tmp}")
    cmds += [f'chmod a+x {tmp}', f'mv -f {tmp} {DAEMON}',
             f'grep -q DC_USB_INSTALLER {STARTUP} || echo "{MARK}" >> {STARTUP}',   # the unit's printf takes one argument
             f'grep -q "^{DAEMON} &" {STARTUP} || echo "{DAEMON} &" >> {STARTUP}',
             f'grep -q {PIDF} {STARTUP} || [ "$(tail -1 {STARTUP})" != "{DAEMON} &" ] || '
             f"echo 'echo $! > {PIDF}' >> {STARTUP}",
             'sync', 'mount -ur /fs/mp']
    guest(*cmds)
    out = guest(f'echo "@SIZE $(ls -l {DAEMON})"')
    size = re.search(r'^@SIZE \S+\s+\d+\s+\S+\s+\S+\s+(\d+)', out, re.M)
    if not size or int(size[1]) != len(data) or not installed()['daemon']:
        raise OSError('the FMods installer could not be written to the unit')


def wait_ready(limit=900, after=None):
    """wait until the unit's shell answers and the daemon runs (after a restart); False if the daemon never starts"""
    t0 = time.time(); seen = None
    while time.time() - t0 < limit:
        try:
            st = installed()
            if st['running']: return True
            seen = seen or time.time()
            if time.time() - seen > 600: return False      # the shell has answered for 10 minutes (a slow PC): it is not coming
        except OSError: pass
        if after: after()
        time.sleep(5)
    return False


def wait_tools(modname, limit=3600 if os.name == 'nt' else 600):   # ~1 GB from the stick: a slow PC takes long
    """wait until FMods Tools has written its mark and its script has finished copying"""
    t0 = time.time()
    while time.time() - t0 < limit:
        try:
            if installed()['tools'] == modname:
                time.sleep(10); guest('sync'); return True    # the script syncs, then waits for the stick to go
        except OSError: pass
        time.sleep(5)
    return False

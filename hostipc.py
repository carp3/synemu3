# SPDX-License-Identifier: GPL-2.0-or-later
"""Local endpoints between the emulator's processes (QEMU, glhost, vmcu.py, wilink.py, web server).
macOS/Linux: unix sockets in out/<name>.sock. Windows (no AF_UNIX in Python): TCP on 127.0.0.1, one port per name
(SYNEMU_PORT_BASE, default 18450)."""
import os, socket
WINDOWS = os.name == 'nt'
WINDOWS_PACED = WINDOWS and os.environ.get('SYNEMU_WINDOWS_PACED') == '1'
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out')
NAMES = ('monitor', 'shell', 'vmcu', 'shell2', 'glbridge', 'wifi', 'wifi-net', 'files', 'pad')
BASE = int(os.environ.get('SYNEMU_PORT_BASE', '18450'))


def path(name):
    return os.path.join(OUT, name + '.sock')


def port(name):
    return BASE + NAMES.index(name)


def connect(name, timeout=None):
    if WINDOWS:
        s = socket.create_connection(('127.0.0.1', port(name)), timeout=timeout)
    else:
        s = socket.socket(socket.AF_UNIX)
        if timeout is not None: s.settimeout(timeout)
        s.connect(path(name))
    return s


def listen(name):
    if WINDOWS:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(('127.0.0.1', port(name)))
    else:
        if os.path.exists(path(name)): os.unlink(path(name))
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path(name))
    s.listen(1)
    return s


def qemu_addr(name):
    """address options of a QEMU socket chardev / -monitor"""
    return f'host=127.0.0.1,port={port(name)}' if WINDOWS else f'path={path(name)}'


def qemu_monitor():
    return f'tcp:127.0.0.1:{port("monitor")},server=on,wait=off' if WINDOWS else f'unix:{path("monitor")},server=on,wait=off'


def qemu_stream(name):
    """address options of a QEMU -netdev stream"""
    return (f'addr.type=inet,addr.host=127.0.0.1,addr.port={port(name)}' if WINDOWS
            else f'addr.type=unix,addr.path={path(name)}')


def env_addr(name):
    """endpoint for the board model / glhost environment variables (OMAP5_GLSOCK, OMAP5_WLSOCK, GLHOST_SOCK)"""
    return f'tcp:127.0.0.1:{port(name)}' if WINDOWS else path(name)


def clear(name):
    if not WINDOWS and os.path.exists(path(name)): os.unlink(path(name))


def exe(root, name):
    """bin/<name>, with .exe on Windows; the bare name (PATH) when not built"""
    p = os.path.join(root, 'bin', name + ('.exe' if WINDOWS else ''))
    return p if os.path.exists(p) else name


def replace(src, dst, tries=50):
    """os.replace that waits for readers on Windows, where a file open in another process (the web server reading
    can_state.json, glhost reading gps.json) cannot be replaced: PermissionError (WinError 5) until it is closed"""
    import time
    for i in range(tries):
        try:
            return os.replace(src, dst)
        except PermissionError:
            if i == tries - 1: raise
            time.sleep(0.01)

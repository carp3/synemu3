# SPDX-License-Identifier: GPL-2.0-or-later
"""hostload.py: what the emulator takes of this computer, for the meter on the Unit page. Anything unknown is left out."""
import ctypes, json, os, re, subprocess, sys, time

ROOT = os.path.dirname(os.path.abspath(__file__))
QEMU = os.path.join(ROOT, 'bin', 'qemu-system-arm')
LAST = {}


def _run(*command):
    return subprocess.run(command, capture_output=True, text=True, timeout=3).stdout


def free_memory():
    """bytes that programs can still get, and all there is"""
    if sys.platform == 'win32':
        class Status(ctypes.Structure):
            _fields_ = [('size', ctypes.c_uint32), ('load', ctypes.c_uint32)] + [(n, ctypes.c_uint64) for n in
                        ('total', 'free', 'total_page', 'free_page', 'total_virtual', 'free_virtual', 'extended')]
        s = Status(size=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)): raise OSError('GlobalMemoryStatusEx')
        return s.free, s.total
    if sys.platform == 'darwin':
        text = _run('/usr/bin/vm_stat')
        pages = {k: int(v) for k, v in re.findall(r'^Pages ([\w ]+):\s+(\d+)\.', text, re.M)}
        size = int(re.search(r'page size of (\d+)', text)[1])
        return (pages['free'] + pages['inactive'] + pages['speculative']) * size, os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES')
    with open('/proc/meminfo') as f: info = dict(re.findall(r'^(\w+):\s+(\d+) kB', f.read(), re.M))
    return int(info['MemAvailable']) * 1024, int(info['MemTotal']) * 1024


def qemu_time():
    """(process ID, seconds of CPU time so far) of this unit's QEMU"""
    if sys.platform == 'win32':
        with open(os.path.join(ROOT, 'out', 'pids.json')) as f: pid = int(json.load(f)['qemu'])
        k = ctypes.windll.kernel32
        k.OpenProcess.restype = ctypes.c_void_p
        k.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.POINTER(ctypes.c_uint64)] * 4
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle: raise OSError('OpenProcess')
        t = [ctypes.c_uint64() for _ in range(4)]
        ok = k.GetProcessTimes(handle, *map(ctypes.byref, t))
        k.CloseHandle(handle)
        if not ok: raise OSError('GetProcessTimes')
        return pid, (t[2].value + t[3].value) / 1e7
    for line in _run('ps', '-axo', 'pid=,time=,command=').splitlines():
        pid, used, command = line.split(None, 2)
        if command.startswith(QEMU + ' '):
            if sys.platform.startswith('linux'):             # ps has whole seconds only
                with open(f'/proc/{pid}/stat') as f: fields = f.read().rpartition(')')[2].split()
                return int(pid), (int(fields[11]) + int(fields[12])) / os.sysconf('SC_CLK_TCK')
            days, _, clock = used.rpartition('-')
            seconds = int(days or 0) * 86400.0
            for k, part in enumerate(reversed(clock.split(':'))): seconds += float(part) * 60 ** k
            return int(pid), seconds
    raise OSError('QEMU is not running')


def state():
    """{'free', 'total': MB, 'cores': of this computer, 'qemu': how many of them QEMU keeps busy since the last call}"""
    out = {'cores': os.cpu_count()}
    try: out['free'], out['total'] = (n >> 20 for n in free_memory())
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError): pass
    try: pid, used = qemu_time()
    except (OSError, ValueError, KeyError, subprocess.SubprocessError): LAST.clear(); return out
    now = time.monotonic()
    if LAST.get('pid') == pid and now > LAST['now']: out['qemu'] = round(max(used - LAST['used'], 0) / (now - LAST['now']), 1)
    LAST.update(pid=pid, used=used, now=now)
    return out

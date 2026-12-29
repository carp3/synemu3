# SPDX-License-Identifier: GPL-2.0-or-later
"""Windows: lets QEMU open a phone for Android Auto, with Windows' own generic USB driver (WinUSB).

Two drivers are in the way. In file transfer mode Windows' MTP driver holds the phone: QEMU opens it, but every request fails, so SYNC's
request to switch to accessory mode never arrives. The phone then comes back as 18d1:2d00 (alone) or 18d1:2d01, 2d04, 2d05 (interface 0 of
several), for which Windows has no driver. This assigns WinUSB by hand from Windows' signed winusb.inf, like "Let me pick from a list" in
the Device Manager: no download, no certificate. In the phone's normal mode only for the moment: once the phone has switched, Windows forgets
that device and finds its usual driver again the next time. For accessory mode Windows remembers it.

  python phone_driver.py                 the accessory interfaces that are there now and their driver
  python phone_driver.py lend VID PID    (hexadecimal) for one connection; asks for administrator rights and returns when the phone can be
                                         passed to the unit; a helper stays for up to a minute, until the phone has switched
"""
import ctypes as C, os, re, sys, tempfile, time
from ctypes import wintypes as W

GUID_TEXT = '{6F1D6F0B-3C0E-4B0B-9C55-5A3E1D2C8A10}'     # interface class of our own: libusb needs one to find the device
# What drives a phone in Windows: file transfer (MTP), WinUSB (USB debugging) or nothing. Other devices are never taken from Windows:
# some phone makers also sell keyboards and card readers. The last two are Samsung's own driver (it comes with Smart Switch) for the
# whole phone; the parts below it have names like USB\VID_04E8&PID_6860&MS_COMP_MTP&..., not MI_00.
PHONE_DRIVERS = {'WUDFWPDMTP', 'WINUSB', '', 'DG_SSUDBUS', 'SSUDBUS2'}
WANTED = re.compile(r'USB\\VID_18D1&PID_(2D00|2D0[145]&MI_00)\\', re.I)


class GUID(C.Structure):
    _fields_ = [('a', W.DWORD), ('b', W.WORD), ('c', W.WORD), ('d', C.c_ubyte * 8)]


class DevInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('cls', GUID), ('inst', W.DWORD), ('reserved', C.c_void_p)]


class InstallParams(C.Structure):
    _fields_ = [('size', W.DWORD), ('flags', W.DWORD), ('flags_ex', W.DWORD), ('hwnd', C.c_void_p), ('handler', C.c_void_p),
                ('context', C.c_void_p), ('queue', C.c_void_p), ('class_reserved', C.c_void_p), ('reserved', W.DWORD), ('path', W.WCHAR * 260)]


class DrvInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('type', W.DWORD), ('reserved', C.c_void_p), ('description', W.WCHAR * 256), ('mfg', W.WCHAR * 256),
                ('provider', W.WCHAR * 256), ('date', W.FILETIME), ('version', C.c_ulonglong)]


class DrvDetail(C.Structure):
    _fields_ = [('size', W.DWORD), ('date', W.FILETIME), ('ids_at', W.DWORD), ('ids_len', W.DWORD), ('reserved', C.c_void_p),
                ('section', W.WCHAR * 256), ('inf', W.WCHAR * 260), ('description', W.WCHAR * 256), ('hardware', W.WCHAR * 1)]


def api():
    s, n = C.WinDLL('setupapi', use_last_error=True), C.WinDLL('newdev', use_last_error=True)
    p, d = C.c_void_p, W.DWORD
    for f, res, args in ((s.SetupDiGetClassDevsW, p, (p, W.LPCWSTR, p, d)), (s.SetupDiEnumDeviceInfo, W.BOOL, (p, d, p)),
                         (s.SetupDiGetDeviceInstanceIdW, W.BOOL, (p, p, W.LPWSTR, d, p)), (s.SetupDiGetDeviceRegistryPropertyW, W.BOOL, (p, p, d, p, p, d, p)),
                         (s.SetupDiDestroyDeviceInfoList, W.BOOL, (p,)), (s.SetupDiSetDeviceRegistryPropertyW, W.BOOL, (p, p, d, p, d)), (n.DiUninstallDevice, W.BOOL, (p, p, p, d, p)), (s.SetupDiGetDeviceInstallParamsW, W.BOOL, (p, p, p)),
                         (s.SetupDiSetDeviceInstallParamsW, W.BOOL, (p, p, p)), (s.SetupDiBuildDriverInfoList, W.BOOL, (p, p, d)),
                         (s.SetupDiEnumDriverInfoW, W.BOOL, (p, p, d, d, p)), (s.SetupDiGetDriverInfoDetailW, W.BOOL, (p, p, p, p, d, p)), (s.SetupDiCreateDevRegKeyW, p, (p, p, d, d, d, p, p)),
                         (n.DiInstallDevice, W.BOOL, (p, p, p, p, d, p))):
        f.restype, f.argtypes = res, args
    return s, n


def check(ok, what):
    if not ok: raise OSError(f'{what}: {C.WinError(C.get_last_error())}')


def interfaces(s, h, wanted=WANTED):
    """[(device, instance id, driver service)] of the devices whose instance id matches"""
    out, i = [], 0
    while True:
        dev = DevInfo(); dev.size = C.sizeof(dev)
        if not s.SetupDiEnumDeviceInfo(h, i, C.byref(dev)): return out
        i += 1; b = C.create_unicode_buffer(400)
        if not s.SetupDiGetDeviceInstanceIdW(h, C.byref(dev), b, 400, None) or not wanted.match(b.value): continue
        ident = b.value; v = C.create_unicode_buffer(200)
        ok = s.SetupDiGetDeviceRegistryPropertyW(h, C.byref(dev), 4, None, v, 400, None)      # SPDRP_SERVICE
        out.append((dev, ident, v.value if ok else ''))


def install(s, n, h, dev):
    import winreg
    key = s.SetupDiCreateDevRegKeyW(h, C.byref(dev), 1, 0, 1, None, None)                     # DICS_FLAG_GLOBAL, DIREG_DEV
    check(key != C.c_void_p(-1).value, 'registry key')
    try: winreg.SetValueEx(int(key), 'DeviceInterfaceGUIDs', 0, winreg.REG_MULTI_SZ, [GUID_TEXT])
    finally: winreg.CloseKey(int(key))
    # Windows offers only drivers of the device's class, and the MTP driver's is WPD: SPDRP_CLASSGUID = USBDevice
    cls = C.create_unicode_buffer('{88BAE032-5A81-49f0-BC3D-A4FF138216D6}')
    check(s.SetupDiSetDeviceRegistryPropertyW(h, C.byref(dev), 8, cls, C.sizeof(cls)), 'device class')
    q = InstallParams(); q.size = C.sizeof(q)
    check(s.SetupDiGetDeviceInstallParamsW(h, C.byref(dev), C.byref(q)), 'read install settings')
    q.flags |= 0x10000; q.flags_ex |= 0x800                                                   # DI_ENUMSINGLEINF, ALLOWEXCLUDEDDRVS
    q.path = os.path.join(os.environ['SystemRoot'], 'INF', 'winusb.inf')
    check(s.SetupDiSetDeviceInstallParamsW(h, C.byref(dev), C.byref(q)), 'choose winusb.inf')
    check(s.SetupDiBuildDriverInfoList(h, C.byref(dev), 1), 'read winusb.inf')                # SPDIT_CLASSDRIVER
    found, i = [], 0
    while True:                                                                               # by hardware ID: the names are translated
        r = DrvInfo(); r.size = C.sizeof(r)
        if not s.SetupDiEnumDriverInfoW(h, C.byref(dev), 1, i, C.byref(r)): break
        i += 1; b = C.create_string_buffer(8192); x = DrvDetail.from_buffer(b); x.size = C.sizeof(DrvDetail)
        if s.SetupDiGetDriverInfoDetailW(h, C.byref(dev), C.byref(r), b, 8192, None):
            found.append((C.wstring_at(C.addressof(b) + DrvDetail.hardware.offset).upper(), r))
    r = next((r for k, r in found if k == 'USB\\MS_COMP_WINUSB'), None)
    if r is None: raise OSError('no generic driver in winusb.inf: %s' % [k for k, _ in found])
    reboot = W.BOOL()
    check(n.DiInstallDevice(None, h, C.byref(dev), C.byref(r), 0, C.byref(reboot)), 'assign the driver')


class Devices:
    """the USB devices Windows knows; present: only those plugged in"""
    def __init__(self, present=True):
        self.cm = C.WinDLL('cfgmgr32'); self.s, self.n = api(); self.h = self.s.SetupDiGetClassDevsW(None, 'USB', None, 6 if present else 4)   # DIGCF_PRESENT | ALLCLASSES
        check(self.h != C.c_void_p(-1).value, 'device list')
    def __enter__(self): return self
    def __exit__(self, *_): self.s.SetupDiDestroyDeviceInfoList(self.h)
    def find(self, wanted): return interfaces(self.s, self.h, wanted)
    def assign(self, dev): install(self.s, self.n, self.h, dev)
    def started(self, dev):
        st, problem = W.ULONG(), W.ULONG()
        return self.cm.CM_Get_DevNode_Status(C.byref(st), C.byref(problem), dev.inst, 0) == 0 and bool(st.value & 8) and not problem.value   # DN_STARTED
    def forget(self, dev): check(self.n.DiUninstallDevice(None, self.h, C.byref(dev), 0, None), 'forget the device')


def accessory():
    """[(instance id, driver)] of phones in accessory mode"""
    with Devices() as d: return [(i, v) for _, i, v in d.find(WANTED)]


def lend(vid, pid, say):
    """administrator: WinUSB for the phone vid:pid until it has switched to accessory mode"""
    base = 'USB' + r'\\' + 'VID_%04X&PID_%04X' % (vid, pid)
    parts, whole = re.compile(base + r'&MI_\d\d\\', re.I), re.compile(base + r'\\', re.I)
    every = re.compile(base + r'[&\\]', re.I)
    lent = []
    try:
        with Devices() as d:
            found = d.find(parts) or d.find(whole)
            if not found: raise OSError('the phone is not there')
            drivers = {v for _, _, v in found + d.find(every)}         # a maker's own driver can have the file transfer part below it
            if not any(v.upper() in PHONE_DRIVERS for v in drivers):
                raise OSError('Windows does not use it as a phone (driver: %s). Choose file transfer on the phone and try again.' % ', '.join(sorted(drivers)))
            for dev, ident, service in found:
                if vid == 0x18d1 and 0x2d00 <= pid <= 0x2d05: continue            # it has switched already: only the loop below
                if service.upper() != 'WINUSB': lent.append(ident); d.assign(dev)
        end = time.time() + 15
        while lent and time.time() < end:                 # it can fail to start when another program uses it meanwhile
            with Devices() as d:
                if all(d.started(dev) for dev, ident, _ in d.find(parts) + d.find(whole) if ident in lent) and (d.find(parts) or d.find(whole)): break
            time.sleep(0.2)
        else:
            if lent: raise OSError('the phone did not come back with the other driver: unplug it, plug it in and try again')
        say('ready')
        end = time.time() + 60
        while time.time() < end:
            time.sleep(0.2)
            with Devices() as d:
                new = d.find(WANTED)
                for dev, _, service in new:
                    if not service: d.assign(dev)
            if new: break
    except OSError as e: say('error: %s' % e)
    finally:                                              # Windows forgets the loan, and with it our driver choice
        with Devices(present=False) as d:
            for dev, ident, _ in d.find(parts) + d.find(whole):
                if ident in lent: d.forget(dev)
        if lent:
            import subprocess                             # still plugged in (never switched): Windows finds its usual driver now
            subprocess.run(['pnputil', '/scan-devices'], capture_output=True, creationflags=0x08000000)


def elevated(args):
    """start this file as administrator (OSError when the user says no)"""
    class Info(C.Structure):
        _fields_ = [('size', W.DWORD), ('mask', W.ULONG), ('hwnd', W.HWND), ('verb', W.LPCWSTR), ('file', W.LPCWSTR), ('params', W.LPCWSTR), ('dir', W.LPCWSTR),
                    ('show', C.c_int), ('inst', W.HINSTANCE), ('idlist', C.c_void_p), ('cls', W.LPCWSTR), ('key', W.HKEY), ('hot', W.DWORD), ('icon', W.HANDLE), ('process', W.HANDLE)]
    x = Info(); x.size = C.sizeof(x); x.mask = 0x40; x.verb = 'runas'; x.file = sys.executable; x.params = f'"{os.path.abspath(__file__)}" {args}'; x.show = 0
    sh, k = C.WinDLL('shell32', use_last_error=True), C.WinDLL('kernel32', use_last_error=True)
    check(sh.ShellExecuteExW(C.byref(x)), 'administrator rights')
    k.CloseHandle.argtypes = [W.HANDLE]; k.CloseHandle(x.process)


def borrow(vid, pid):
    """make the phone usable for QEMU; returns when it is (OSError with the reason otherwise)"""
    fd, path = tempfile.mkstemp('.txt', 'phone_driver'); os.close(fd)      # an administrator's process cannot answer here directly
    elevated('lend %04x %04x "%s"' % (vid, pid, path)); end = time.time() + 40
    while time.time() < end:
        time.sleep(0.2)
        with open(path, encoding='utf-8') as f: said = f.read()
        if said.startswith('ready'): return
        if said.endswith('\n'): raise OSError(said.strip().replace('error: ', '', 1))
    raise OSError('Windows did not finish assigning the driver')


if __name__ == '__main__':
    if os.name != 'nt': sys.exit('only needed on Windows')
    if sys.argv[1:2] == ['lend']:
        vid, pid = int(sys.argv[2], 16), int(sys.argv[3], 16)
        if len(sys.argv) > 4:
            def say(t):
                with open(sys.argv[4], 'a', encoding='utf-8') as f: f.write(t + '\n')
            lend(vid, pid, say)
        else:
            try: borrow(vid, pid); print('ready')
            except OSError as e: sys.exit(str(e))
    else:
        for ident, service in accessory() or [('\\no phone in accessory mode', '-')]: print(ident.split('\\')[1], 'driver:', service or 'none')

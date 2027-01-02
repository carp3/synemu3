#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the emulator's disk and boot images from a SYNC 3 firmware update package.

    python3 prepare.py PATH

PATH is a supported firmware package (see FIRMWARES below; for example NU5T-14G381-AE.tar.gz, also under the
name CyanLabs gives it, NU5T-14G381-AE_<number>.TAR.GZ), or a folder that contains it (for example the unpacked
USB update folder with SyncMyRide/). Nothing is changed in PATH. Output goes to out/:

    out/fw/QNX-IFS         boot image, as in the package
    out/ford-emmc.raw      4 GiB eMMC: the package's apps.img + two empty data partitions (never written later)
    out/QNX-IFS-emu        boot image with the emulator's changes (tools/build_ifs.py)
    out/emmc.qcow2         overlay with the emulator's eMMC changes (tools/emmc_patch.py)

Run it again after an update of this project; --force accepts a package whose checksum is not the tested one.
"""
import argparse, hashlib, os, shutil, struct, subprocess, sys, tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / 'tools'))
import qnx6, ifs_patch

# Supported firmware packages (APIM software part number -> SYNC version and checksums). Both are Europe with
# navigation. Download: https://cyanlabs.net/fhub/sync3/sw-db/?ivsu=<part number>
FIRMWARES = {
    'NU5T-14G381-AD': {
        'version': 'SYNC 3.4.23188',
        'package': 'e80fdbd52eb199be57e2a8155d5244c23831852f32e650dd288d291806d753de',
        'QNX-IFS': '0c84baebdd57a3f39429c3285c38a2e297fb20fec01852a328c0548f68e677c9',
        'apps.img': 'fb5d9fda544cbd6afb8f70983a22a730c0e0d6b18c3f586c758ecac590411c00',
    },
    'NU5T-14G381-AE': {
        'version': 'SYNC 3.4.26057',
        'package': '59a7a0bbd40b835d016f89c1272303695706a223c09a5d565cc157771e3bbf58',
        'QNX-IFS': '950f7cd21760df0110b5b8126667997c8f2894baa88374a961b11e6723309995',
        'apps.img': '394c0e837fbca42877449db8e1a68b43b5b171b5b35b839f3e1d18e81fb59587',
    },
}
SUPPORTED = ', '.join(f"{p} ({f['version']})" for p, f in FIRMWARES.items())
OUT = ROOT / 'out'
MiB, GiB = 1 << 20, 1 << 30
DATA_PART = 1008 * MiB        # /fs/images (type 180) and /fs/rwdata (type 181), as on the unit


def part_number(name):
    """'NU5T-14G381-AE.tar.gz', 'NU5T-14G381-AE_1778770590000.TAR.GZ' -> 'NU5T-14G381-AE' (None if unknown)"""
    n = name.upper()
    if not (n.endswith('.TAR.GZ') or n.endswith('.TGZ')):
        return None
    return next((p for p in FIRMWARES if n.startswith(p + '.') or n.startswith(p + '_')), None)


def find_package(path):
    p = Path(path).expanduser()
    if p.is_file():
        return p
    if p.is_dir():
        for f in sorted(p.rglob('*')):
            if f.is_file() and part_number(f.name):
                return f
    sys.exit(f'No supported firmware package found in {p}. Supported: {SUPPORTED}')


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while chunk := f.read(8 * MiB):
            h.update(chunk)
    return h.hexdigest()


def check(fw, name, digest, force):
    if digest == FIRMWARES[fw][name]:
        return
    msg = f'{name}: checksum does not match {fw} ({FIRMWARES[fw]["version"]}).'
    if not force:
        sys.exit(msg + ' Use the package named in README.md, or run with --force to try anyway.')
    print('warning:', msg)


def sparse(f):
    """Windows: mark the image sparse. Otherwise NTFS fills every gap before a write with zeros on disk (4 GiB for
    the backup superblocks at the partition ends; the first start took most of an hour on a slow PC)."""
    if os.name != 'nt': return                      # APFS / ext4 files are sparse anyway
    import ctypes, msvcrt
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                  wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k.DeviceIoControl(msvcrt.get_osfhandle(f.fileno()), 0x900c4, None, 0, None, 0, ctypes.byref(wintypes.DWORD()), None)


def progress(done, total, what):
    print(f'\r  {what}: {done * 100 // total:3d}%', end='', flush=True)


def build_raw(fw, pkg, force):
    """MBR | apps.img at LBA 2048 (type 177) | empty QNX6 (180) | empty QNX6 (181) | DPS header in sector 2."""
    raw = OUT / 'ford-emmc.raw'
    tmp = raw.with_suffix('.part')
    with tarfile.open(pkg, 'r:gz') as outer:
        apps_tgz = outer.extractfile(outer.getmember('apps.tar.gz'))
        with tarfile.open(fileobj=apps_tgz, mode='r|gz') as inner:
            for m in inner:
                if m.name.lstrip('./') != 'apps.img':
                    continue
                size = m.size
                src = inner.extractfile(m)
                h = hashlib.sha256()
                with open(tmp, 'wb') as f:
                    sparse(f)
                    f.truncate(4 * GiB)
                    f.seek(2048 * 512)
                    done = 0
                    while chunk := src.read(8 * MiB):
                        f.write(chunk)
                        h.update(chunk)
                        done += len(chunk)
                        progress(done, size, 'apps.img')
                print()
                break
            else:
                sys.exit('apps.img not found in apps.tar.gz')
    check(fw, 'apps.img', h.hexdigest(), force)
    sectors = size // 512
    parts = [(0xb1, 2048, sectors)]
    start = (2048 + sectors + 2047) // 2048 * 2048
    for kind in (0xb4, 0xb5):
        parts.append((kind, start, DATA_PART // 512))
        start += DATA_PART // 512
    mbr = bytearray(512)
    for i, (kind, lba, n) in enumerate(parts):
        struct.pack_into('<B3sB3sII', mbr, 446 + 16 * i, 0, b'\xfe\xff\xff', kind, b'\xfe\xff\xff', lba, n)
    mbr[510:] = b'\x55\xaa'
    with open(tmp, 'r+b') as f:
        f.seek(0)
        f.write(mbr)
        # DPS (device parameter storage) header the boot scripts look for: magic, then zeros
        f.seek(2 * 512)
        f.write(struct.pack('<I', 0xdeadbeaf) + bytes(508))
        for kind, lba, n in parts[1:]:
            qnx6.make(f, lba * 512, n * 512)
    tmp.replace(raw)   # rename() fails on Windows when an earlier, failed prepare left raw
    return raw


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('path', help=f'firmware package or a folder containing it; supported: {SUPPORTED}')
    ap.add_argument('--force', action='store_true', help='accept a package with an unexpected checksum')
    a = ap.parse_args()
    pkg = find_package(a.path)
    print(f'Firmware package: {pkg}')
    print('Checking the package (sha256) ...')
    digest = sha256_file(pkg)
    fw = next((p for p, f in FIRMWARES.items() if f['package'] == digest), None) or part_number(pkg.name)
    if not fw:
        sys.exit(f'{pkg.name}: not a supported firmware package. Supported: {SUPPORTED}')
    print(f'  {fw} ({FIRMWARES[fw]["version"]})')
    check(fw, 'package', digest, a.force)

    (OUT / 'fw').mkdir(parents=True, exist_ok=True)
    with tarfile.open(pkg, 'r:gz') as t:
        data = t.extractfile(t.getmember('QNX-IFS')).read()
    check(fw, 'QNX-IFS', hashlib.sha256(data).hexdigest(), a.force)
    (OUT / 'fw' / 'QNX-IFS').write_bytes(data)
    (OUT / 'fw' / 'firmware.txt').write_text(fw + '\n')      # which package out/ was built from

    print('Building the eMMC image from the firmware (its stock 4 GiB; the room for apps you chose is added at the first start) ...')
    raw = build_raw(fw, pkg, a.force)
    for stale in ('emmc.qcow2', 'state.qcow2', 'maps.qcow2'):
        if (OUT / stale).exists():
            print(f'  removing old out/{stale} (built from the previous image)')
            (OUT / stale).unlink()

    print('Building the guest libraries ...')
    shim = ROOT / 'src' / 'shim'
    prebuilt = shim / 'prebuilt'                 # Windows package: built by CI (src/shim/build.sh needs no firmware)
    if prebuilt.is_dir():
        (shim / 'out').mkdir(exist_ok=True)
        for f in prebuilt.iterdir(): shutil.copy(f, shim / 'out' / f.name)
        subprocess.run([sys.executable, str(shim / 'agnss_orig.py'), str(raw), str(shim / 'out' / 'libagnsT.so.1')], check=True)
    else:
        subprocess.run(['bash', str(shim / 'build.sh'), str(raw)], check=True)

    print('Building the boot image ...')
    subprocess.run([sys.executable, str(ROOT / 'tools' / 'build_ifs.py')], check=True)
    print('Building the eMMC overlay ...')
    subprocess.run([sys.executable, str(ROOT / 'tools' / 'emmc_patch.py'), str(raw)], check=True)
    if not (ROOT / 'config' / 'asbuilt.json').exists():
        shutil.copy(ROOT / 'config' / 'asbuilt.example.json', ROOT / 'config' / 'asbuilt.json')
    import setup_voice; setup_voice.offer(str(pkg.resolve().parent))
    print('\nDone.' if os.name == 'nt' else '\nDone. Start the emulator with ./start.sh, then open the web interface with ./web.sh')


if __name__ == '__main__':
    main()

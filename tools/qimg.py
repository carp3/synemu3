# SPDX-License-Identifier: GPL-2.0-or-later
"""Write bytes into a qcow2 image at an offset, safely on every host.

qemu-io's `write -s FILE` reads FILE with fopen(..., "r"): on Windows that is text mode, so data stops at the first
0x1A byte (and CR LF turns into LF), and qemu-io then repeats what it read to fill the length. The image gets wrong
bytes without any error. Instead, qemu-img copies a raw file into a window (offset, size) of the image, reading its
input in binary. The window has to start and end on 512-byte sectors, so a write that doesn't is widened with the
image's own bytes first."""
import json, os, subprocess, tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SECT = 512


def tool(n):
    p = os.path.join(HERE, 'bin', n + ('.exe' if os.name == 'nt' else ''))
    return p if os.path.exists(p) else n


def _run(*cmd):
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode: raise OSError(f'{os.path.basename(cmd[0])} failed: {(r.stderr or r.stdout).strip()}')
    return r.stdout


def _window(img, off, n):
    return {'driver': 'raw', 'offset': off, 'size': n,
            'file': {'driver': 'qcow2', 'file': {'driver': 'file', 'filename': os.path.abspath(img)}}}


def _opts(img, off, n):
    """the same window as key=value options (--target-image-opts takes no json:); a comma in the path is doubled"""
    return (f'driver=raw,offset={off},size={n},file.driver=qcow2,file.file.driver=file,'
            f'file.file.filename={os.path.abspath(img).replace(",", ",,")}')


def read(img, off, n):
    """n bytes at off (any alignment), through the image's whole backing chain"""
    a = off - off % SECT; m = -(-(off + n - a) // SECT) * SECT
    fd, name = tempfile.mkstemp(prefix='synemu-'); os.close(fd)
    try:
        _run(tool('qemu-img'), 'convert', '-U', '-O', 'raw', 'json:' + json.dumps(_window(img, a, m)), name)
        with open(name, 'rb') as f: return f.read()[off - a:off - a + n]
    finally: os.unlink(name)


def write(img, off, data):
    """put data at off of img (QEMU must not have the image open)"""
    data = bytes(data)
    a = off - off % SECT; end = off + len(data); e = -(-end // SECT) * SECT
    if a != off: data = read(img, a, off - a) + data
    if e != end: data += read(img, end, e - end)
    fd, name = tempfile.mkstemp(prefix='synemu-'); os.close(fd)
    try:
        with open(name, 'wb') as f: f.write(data)
        _run(tool('qemu-img'), 'convert', '-n', '-S', '0', '-f', 'raw', name,
             '--target-image-opts', _opts(img, a, len(data)))
    finally: os.unlink(name)
    if read(img, a, len(data)) != data: raise OSError(f'writing {os.path.basename(img)} at {off} did not stick')

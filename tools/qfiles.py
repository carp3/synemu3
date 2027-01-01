# SPDX-License-Identifier: GPL-2.0-or-later
"""Files in the running unit, through the board model's file pipe and /proc/boot/synemu-files (src/shim/files.c).

  python3 tools/qfiles.py ls /fs/rwdata
  python3 tools/qfiles.py get /fs/mp/etc/version.txt local.txt
  python3 tools/qfiles.py put local.bin /fs/tmpfs/x.bin
  python3 tools/qfiles.py mkdir|rm|rmtree PATH;  mv FROM TO
One client at a time (QEMU serves one connection; web/server.py keeps it while it runs)."""
import os, socket, stat as st_, struct, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import hostipc

CHUNK = 0x40000                       # MAXIO in files.c
DEPTH = 4                             # requests in flight during a transfer
ERRNO = {1: 'Not allowed', 2: 'No such file or folder', 5: 'Input/output error', 13: 'Permission denied',
         17: 'Already exists', 20: 'Not a folder', 21: 'Is a folder', 22: 'Invalid argument', 28: 'Disk full',
         30: 'Read-only file system', 36: 'Name too long', 39: 'Folder not empty', 48: 'Not supported',
         66: 'Folder not empty', 18: 'Not on the same file system', 16: 'Busy'}


NO_ANSWER = ('No answer from the unit ({}). Is it running? Right after an update, run install.sh (or prepare.py) '
             'once and start the unit again: the file access needs the new QEMU and boot image.')


class Error(OSError):
    pass


class Client:
    def __init__(self, timeout=20):
        self.timeout = timeout
        self.s = None
        self.id = 0
        self.lock = threading.Lock()

    def close(self):
        if self.s:
            try: self.s.close()
            except OSError: pass
        self.s = None

    def _connect(self):
        if self.s is None:
            self.s = hostipc.connect('files', 3.0)
            self.s.settimeout(self.timeout)
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 21)

    def _recv(self, n):
        b = bytearray()
        while len(b) < n:
            k = self.s.recv(min(n - len(b), 1 << 20))
            if not k: raise Error('the unit closed the file connection')
            b += k
        return bytes(b)

    def _send(self, op, payload):
        self.id = (self.id + 1) & 0xffffffff
        self.s.sendall(struct.pack('<4I', 0x51465953, self.id, op, len(payload)) + payload)
        return self.id

    def _reply(self, want):
        while True:
            magic, rid, status, n = struct.unpack('<IIiI', self._recv(16))
            if magic != 0x52465953: raise Error('the file connection lost track')
            data = self._recv(n)
            if rid == want: return status, data

    def call(self, op, payload=b'', what='', timeout=None):
        """one request; raises Error with the unit's reason"""
        with self.lock:
            for attempt in (0, 1):
                try:
                    self._connect()
                    if timeout: self.s.settimeout(timeout)
                    try: status, data = self._reply(self._send(op, payload))
                    finally:
                        if timeout and self.s: self.s.settimeout(self.timeout)
                    break
                except (OSError, socket.timeout) as e:
                    self.close()
                    if isinstance(e, Error) or attempt: raise Error(NO_ANSWER.format(e))
        if status < 0: raise Error(f'{what}: {ERRNO.get(-status, "error %d" % -status)}' if what else ERRNO.get(-status, str(status)))
        return data

    # ---- operations
    def ping(self, timeout=None):
        return self.call(1, timeout=timeout).decode()

    def load(self, timeout=2):
        """(time, idle time of CPU 0, of CPU 1, all ns; free memory in bytes), or None while a file is being copied"""
        if self.lock.locked(): return None
        return struct.unpack('<4Q', self.call(9, timeout=timeout))

    def net(self, what, timeout=4):
        """text of the unit's netstat ('ports', 'routes') or pfctl ('firewall', 'rules'); None while a file is being copied"""
        if self.lock.locked(): return None
        return self.call(10, struct.pack('<I', ('ports', 'routes', 'firewall', 'rules').index(what)), timeout=timeout).decode('ascii', 'replace')

    @staticmethod
    def _entries(data):
        out, p = [], 0
        while p < len(data):
            flag, = struct.unpack_from('<H', data, p); p += 2
            if flag == 0xffff:
                n, = struct.unpack_from('<H', data, p); p += 2
                out.append({'name': data[p:p+n].decode('utf-8', 'replace'), 'type': '?', 'size': 0, 'mtime': 0, 'mode': 0}); p += n
                continue
            mode, size, mtime, n = struct.unpack_from('<IQIH', data, p); p += 18
            name = data[p:p+n].decode('utf-8', 'replace'); p += n
            ln, = struct.unpack_from('<H', data, p); p += 2
            link = data[p:p+ln].decode('utf-8', 'replace'); p += ln
            t = {st_.S_IFDIR: 'd', st_.S_IFREG: 'f', st_.S_IFLNK: 'l'}.get(st_.S_IFMT(mode), 'o')
            e = {'name': name, 'type': t, 'size': size, 'mtime': mtime, 'mode': mode & 0o7777}
            if link: e['link'] = link
            out.append(e)
        return out

    def list(self, path):
        return sorted(self._entries(self.call(2, path.encode() + b'\0', path)), key=lambda e: (e['type'] != 'd', e['name'].lower()))

    def stat(self, path):
        return self._entries(self.call(3, path.encode() + b'\0', path))[0]

    def mkdir(self, path):
        self.call(6, path.encode() + b'\0', path)

    def remove(self, path, tree=False):
        self.call(7, struct.pack('<I', 1 if tree else 0) + path.encode() + b'\0', path)

    def rename(self, a, b):
        self.call(8, a.encode() + b'\0' + b.encode() + b'\0', a)

    def read(self, path, out, size=None, progress=None):
        """copy the file into the writable binary stream out; returns bytes copied"""
        if size is None: size = self.stat(path)['size']
        pb, done = path.encode() + b'\0', 0
        with self.lock:
            self._connect()
            try:
                ids, off = [], 0
                while off < size or ids:
                    while off < size and len(ids) < DEPTH:
                        ids.append(self._send(4, struct.pack('<QI', off, min(CHUNK, size - off)) + pb)); off += CHUNK
                    status, data = self._reply(ids.pop(0))
                    if status < 0: raise Error(f'{path}: {ERRNO.get(-status, status)}')
                    out.write(data); done += len(data)
                    if progress: progress(done, size)
                    if len(data) < CHUNK and done < size:      # the file got shorter meanwhile
                        for i in ids: self._reply(i)
                        break
            except (OSError, socket.timeout) as e:
                self.close()
                raise e if isinstance(e, Error) else Error(f'the unit stopped answering ({e})')
        return done

    def write(self, path, src, size, progress=None):
        """copy size bytes from the readable binary stream src into a new file path (replaced if it exists)"""
        pb, done = path.encode() + b'\0', 0
        offs = list(range(0, size, CHUNK)) or [0]                 # an empty file is one empty write
        with self.lock:
            self._connect()
            try:
                ids, i = [], 0
                while i < len(offs) or ids:
                    while i < len(offs) and len(ids) < DEPTH:
                        want = min(CHUNK, size - offs[i])
                        data = src.read(want) if want else b''
                        if len(data) < want: raise Error('the upload ended early')
                        ids.append(self._send(5, struct.pack('<QI', offs[i], 1 if i == 0 else 0) + pb + data)); i += 1
                    status, data = self._reply(ids.pop(0))
                    if status < 0:
                        for r in ids: self._reply(r)
                        raise Error(f'{path}: {ERRNO.get(-status, status)}')
                    done += struct.unpack('<I', data)[0]
                    if progress: progress(done, size)
            except (OSError, socket.timeout) as e:
                if not isinstance(e, Error): self.close()
                raise e if isinstance(e, Error) else Error(f'the unit stopped answering ({e})')
        return done


def main(a):
    c = Client()
    if not a or a[0] == 'ping': print(c.ping()); return
    cmd = a[0]
    if cmd == 'ls':
        for e in c.list(a[1] if len(a) > 1 else '/'):
            print(f"{e['type']} {e['mode']:04o} {e['size']:>12} {time.strftime('%Y-%m-%d %H:%M', time.gmtime(e['mtime']))} {e['name']}"
                  + (f" -> {e['link']}" if 'link' in e else ''))
    elif cmd == 'get':
        t = time.time()
        with open(a[2] if len(a) > 2 else os.path.basename(a[1]), 'wb') as f: n = c.read(a[1], f)
        print(f'{n} bytes in {time.time() - t:.2f} s')
    elif cmd == 'put':
        t = time.time()
        with open(a[1], 'rb') as f: n = c.write(a[2], f, os.path.getsize(a[1]))
        print(f'{n} bytes in {time.time() - t:.2f} s')
    elif cmd == 'mkdir': c.mkdir(a[1])
    elif cmd == 'rm': c.remove(a[1])
    elif cmd == 'rmtree': c.remove(a[1], tree=True)
    elif cmd == 'mv': c.rename(a[1], a[2])
    else: sys.exit(__doc__)


if __name__ == '__main__':
    try: main(sys.argv[1:])
    except Error as e: sys.exit(str(e))

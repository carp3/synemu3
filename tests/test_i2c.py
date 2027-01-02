# SPDX-License-Identifier: GPL-2.0-or-later
"""I2C chips in Python (i2c.py, i2c_chips), alone and behind the board model (QEMU's qtest mode): no firmware needed."""
import contextlib, io, json, os, shutil, socket, struct, subprocess, sys, tempfile, threading, time, unittest
from unittest.mock import patch
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import hostipc, i2c, i2c_adapters
from i2c_chips import passthrough

QEMU = os.environ.get('SYNEMU_QEMU') or hostipc.exe(ROOT, 'qemu-system-arm')
CON, CNT, DATA, SA, STAT, IE, SYSC = 0xa4, 0x98, 0x9c, 0xac, 0x88, 0x84, 0x10
NACK, ARDY, RRDY, XRDY, BB = 2, 4, 8, 16, 0x1000
BASE = {1: 0x48070000, 2: 0x48072000, 3: 0x48060000, 4: 0x4807a000, 5: 0x4807c000}


class Blocks(i2c.Chip):
    """Registers that hold blocks of data. Each wake-up refuses the first access; go (an event) holds it busy."""
    bus, addr = 4, 0x10
    DATA = bytes(range(256)) + b'end'

    def __init__(self): super().__init__(); self.at = 0; self.written = {}; self.asleep = True; self.go = threading.Event(); self.go.set()

    def ready(self):
        if self.asleep or not self.go.is_set(): self.asleep = False; raise i2c.Nack

    def write(self, data):
        self.ready()
        if data: self.at = data[0]
        if data[1:]: self.written[data[0]] = data[1:]

    def read(self, n): self.ready(); return self.written.get(self.at, self.DATA)[:n].ljust(n, b'\0')


def retry(f):
    """every 5 ms until the chip answers, like the unit's drivers"""
    for _ in range(600):
        try: return f()
        except i2c.Nack: time.sleep(0.005)
    raise AssertionError('the chip never answered')


def read(chip, reg, n):
    def once(): chip.write(bytes([reg])); return chip.read(n)
    return retry(once)


class Chips(unittest.TestCase):
    def test_register_chip(self):
        chip = i2c.load({'accelerometer': {}})[5, 0x53]
        chip.write(b'\x32'); self.assertEqual(chip.read(6), b'\x59\x01\0\0\0\0')
        chip.write(b'\x2d\x08\x09'); chip.write(b'\x2d'); self.assertEqual(chip.read(2), b'\x08\x09')

    def test_config(self):
        self.assertEqual(i2c.claims(i2c.load({'accelerometer': {}})), '5:53')
        with self.assertRaises(ValueError): i2c.load({'accelerometer': {'no': 1}})

    def test_pmic(self):
        chip = i2c.load({'pmic': {}})[1, 0x48]
        def value(reg): chip.write(bytes([reg])); return chip.read(1)[0]
        self.assertEqual(value(0x23) * 10000 + 430001, 1060001)                 # as dvfsmgr converts it
        self.assertEqual(chip.state()['cpu_voltage'], 1.06)
        chip.write(b'\x23\x30'); self.assertEqual(value(0x23), 0x30)
        self.assertEqual(value(0xb1), 0)
        chip = i2c.load({'pmic': {'reset_status': '0x10'}})[1, 0x48]
        chip.write(b'\xb1\0'); self.assertEqual(value(0xb1), 0x10)

    def test_sensor_values(self):
        chips = i2c.load({'gyro': {'z': -12.5}, 'accelerometer': {'x': '0.5'}}); gyro, acc = chips[2, 0x68], chips[5, 0x53]
        def read(chip, reg, n): chip.write(bytes([reg])); return struct.unpack(f'<{n}h', chip.read(2 * n))
        self.assertEqual(read(gyro, 0xa8, 3), (0, 0, -1429)); self.assertEqual(read(acc, 0x32, 3), (172, 0, 0))
        gyro.set('x', '245'); gyro.set('temperature', '-3'); self.assertEqual(read(gyro, 0xa8, 3), (28000, 0, -1429))
        gyro.write(b'\xa6'); self.assertEqual(gyro.read(2), b'\xfd\x0f')
        acc.set('z', -3); self.assertEqual(read(acc, 0x36, 1), (-1034,))
        gyro.set('fail', 'on')
        with self.assertRaises(i2c.Nack): gyro.write(b'\x27')
        gyro.set('fail', 'off'); gyro.write(b'\x27'); self.assertEqual(gyro.read(1), b'\x0f')
        for chip, name, value in ((gyro, 'z', 251), (gyro, 'z', 'nan'), (gyro, 'z', 'fast'), (gyro, 'w', 1), (gyro, 'fail', 2),
                                  (gyro, 'temperature', 1.5), (gyro, 'x', True)):
            before = gyro.state()
            with self.assertRaises(ValueError): chip.set(name, value)
            self.assertEqual(gyro.state(), before)
        with self.assertRaises(ValueError): i2c.load({'gyro': {'x': 999}})

    def test_control(self):
        with tempfile.TemporaryDirectory() as d, contextlib.redirect_stdout(io.StringIO()) as out:
            orders = os.path.join(d, 'i2c_set')
            with open(orders, 'w') as f: f.write('gyro z 99\n')                  # left over from the last run
            host = i2c.Host(i2c.load({'gyro': {}, 'pmic': {}})); control = i2c.Control(host, d)
            def state():
                with open(os.path.join(d, 'i2c_state.json')) as f: return json.load(f)
            control.step(); self.assertEqual(state()['gyro'], {'x': 0.0, 'y': 0.0, 'z': 0.0, 'temperature': 0, 'fail': False})
            with open(orders, 'w') as f: f.write('gyro z 12.5\n\nno_chip a 1\ngyro z\ngyro z 1000\npmic cpu_voltage 1\ngyro fail on\n')
            host.transfer(b'W', 1, 0x48, 1, 2, b'\x23\x30'); control.step()
            self.assertEqual((state()['gyro']['z'], state()['gyro']['fail']), (12.5, True))
            self.assertEqual(state()['pmic'], {'reset_status': 0, 'cpu_voltage': 0.91})
            self.assertEqual(out.getvalue().count('ignored'), 4); self.assertEqual(os.listdir(d), ['i2c_state.json'])

    def test_local_chip(self):
        path = os.path.join(ROOT, 'i2c_chips', 'unittest_only.local.py')
        self.addCleanup(sys.modules.pop, 'i2c_chips.unittest_only', None); self.addCleanup(os.remove, path)
        with open(path, 'w') as f: f.write('from i2c import Chip\nclass CHIP(Chip): bus, addr = 3, 0x22\n')
        conf = {'unittest_only': {}}; self.assertEqual(i2c.claims(i2c.load(conf)), '3:22')
        self.assertIs(type(i2c.load(conf)[3, 0x22]), type(i2c.load(conf)[3, 0x22]))
        with open(path, 'w') as f: f.write('from i2c import Chip\nclass CHIP(Chip): bus, addr = 3, 0x23\n')
        os.utime(path, (1, 1)); self.assertEqual(i2c.claims(i2c.load(conf)), '3:23')     # changed
        with self.assertRaises(ImportError): i2c.load({'no_such_chip': {}})

    def test_faulty_chip(self):
        class Bad(i2c.Chip):
            def read(self, n): raise KeyError
        sys.stderr, old = open(os.devnull, 'w'), sys.stderr
        try: self.assertEqual(i2c.Host({(1, 1): Bad()}).transfer(b'R', 1, 1, 1, 2, b''), (b'N', b''))
        finally: sys.stderr.close(); sys.stderr = old


class FakeCh341:
    """libusb with a CH341A: decodes its packets and passes them to chips, one byte at a time as on the wire."""
    def __init__(self, chips):
        self.chips = chips; self.chip = None; self.out = []; self.data = bytearray(); self.log = []; self.failing = False

    def libusb_open_device_with_vid_pid(self, *_): self.log.append('open'); return 1
    def libusb_claim_interface(self, *_): return 0
    def libusb_close(self, _): self.log.append('close')
    def libusb_error_name(self, _): return b'LIBUSB_ERROR_NO_DEVICE'

    def finish(self):                                       # a write ends at the stop or the repeated start
        if self.chip and self.writing: self.chip.write(bytes(self.data))
        self.chip = None; self.data = bytearray()

    def byte(self, value):
        if self.chip is None:
            self.chip = self.chips.get(value >> 1); self.writing = not value & 1; self.fresh = True
            try:
                if self.chip: getattr(self.chip, 'ready', lambda: None)()
            except i2c.Nack: self.chip = None
            return 0 if self.chip else 0x80
        self.data.append(value); return 0

    def packet(self, p):
        assert len(p) <= 32 and p[0] == 0xaa and p[-1] == 0, p.hex()
        at = 1; out = bytearray()
        while at < len(p) - 1:
            c = p[at]; at += 1
            if c == 0x74: self.finish(); self.log.append('start')
            elif c == 0x75: self.finish(); self.log.append('stop')
            elif c == 0x80: out.append(self.byte(p[at])); at += 1
            elif c & 0xc0 == 0xc0:
                n = (c & 0x3f) or 1
                if self.fresh: self.stream = self.chip.read(4096); self.fresh = False
                out += self.stream[:n]; self.stream = self.stream[n:]
            else: assert c & 0xf0 == 0x60, hex(c)
        if out: assert len(out) <= 32; self.out.append(bytes(out))

    def libusb_bulk_transfer(self, _, endpoint, buf, size, done, timeout):
        if self.failing: return -4
        if endpoint == 2: self.packet(buf.raw[:size]); n = size
        else: part = self.out.pop(0); n = len(part); buf[:n] = part
        done._obj.value = n; return 0


class Adapters(unittest.TestCase):
    def setUp(self):
        i2c_adapters.adapter.cache_clear(); self.blocks = Blocks()
        self.usb = FakeCh341({0x11: self.blocks, 0x53: i2c.load({'accelerometer': {}})[5, 0x53]})
        p = patch.object(i2c_adapters, 'libusb', lambda: self.usb); p.start(); self.addCleanup(p.stop)
        self.conf = {'passthrough:blocks': {'adapter': 'ch341', 'bus': 4, 'addr': '0x10', 'device_addr': '0x11'},
                     'passthrough': {'adapter': 'ch341', 'bus': 5, 'addr': 0x53}}

    def test_load(self):
        chips = i2c.load(self.conf); self.assertEqual(i2c.claims(chips), '4:10,5:53')
        self.assertIs(chips[4, 0x10].port, chips[5, 0x53].port); self.assertEqual(self.usb.log, [])   # not opened yet
        for bad in ({'adapter': 'no'}, {'adapter': 'ch341', 'speed': 7}):
            with self.assertRaises(ValueError): i2c.load({'passthrough': {'bus': 1, 'addr': 1, **bad}})

    def test_ch341(self):
        host = i2c.Host(i2c.load(self.conf))
        self.assertEqual(host.transfer(b'W', 5, 0x53, 0, 1, b'\x32'), (b'A', b''))         # repeated start
        self.assertEqual(host.transfer(b'R', 5, 0x53, 1, 6, b''), (b'A', b'\x59\x01\0\0\0\0'))
        self.assertEqual(self.usb.log, ['open', 'start', 'start', 'stop'])
        chip = host.chips[4, 0x10]; block = Blocks.DATA
        def write(data): retry(lambda: (chip.write(data), chip.stop()))
        for n in (1, 2, 31, 32, 33, 64, 65, 128, 259):
            write(b'\x31'); self.assertEqual(retry(lambda: chip.read(n)), block[:n]); chip.stop()
        for n in (1, 13, 14, 15, 127):                                                  # around the packet size
            write(b'\x21' + bytes(range(n))); self.assertEqual(self.blocks.written[0x21], bytes(range(n)))

    def test_refused_and_unplugged(self):
        chip = passthrough.Passthrough('ch341', 1, 0x22)
        with self.assertRaises(i2c.Nack): chip.write(b'\0')
        self.assertEqual(self.usb.log[-1], 'stop')                                      # the bus is free again
        chip.device = 0x53; self.usb.failing = True
        with contextlib.redirect_stdout(io.StringIO()) as out:
            for _ in range(3):
                with self.assertRaises(i2c.Nack): chip.write(b'\0')
        self.assertEqual(out.getvalue().count('NO_DEVICE'), 1); self.assertEqual(self.usb.log[-1], 'close')
        self.usb.failing = False; chip.retry_at = 0
        chip.write(b'\0'); self.assertEqual(chip.read(1), b'\xe5')

    def test_scan(self):
        bus = i2c_adapters.adapter('ch341', speed=400)
        self.assertEqual([a for a in range(8, 0x78) if i2c_adapters.answers(bus, a)], [0x11, 0x53])
        self.assertEqual(i2c_adapters.options(['speed=400', 'device=/dev/i2c-1']), {'speed': 400, 'device': '/dev/i2c-1'})

    @unittest.skipIf(os.name == 'nt', 'Linux interface')
    def test_linux(self):
        import ctypes, errno, fcntl
        calls = []
        def ioctl(fd, request, t):
            self.assertEqual(request, 0x0707); calls.append([(m.addr, m.flags, m.len) for m in t.msgs[:t.nmsgs]])
            last = t.msgs[t.nmsgs - 1]
            if last.addr == 0x22: raise OSError(errno.ENXIO, 'no answer')
            if last.flags: ctypes.memmove(ctypes.cast(ctypes.addressof(last) + LinuxMessage.buf.offset, ctypes.POINTER(ctypes.c_void_p))[0], b'ab\0', last.len)
        LinuxMessage = i2c_adapters.LinuxMessage
        with patch.object(fcntl, 'ioctl', ioctl):
            bus = i2c_adapters.Linux(os.devnull)
            bus.write(0x10, b'\x31'); bus.stop(); self.assertEqual(bus.read(0x10, 3), b'ab\0'); bus.stop()
            bus.write(0x10, b'\x31'); bus.read(0x10, 2)                                  # repeated start
            bus.write(0x22, b'')
            with self.assertRaises(i2c.Nack): bus.stop()
            os.close(bus.fd)
        self.assertEqual(calls, [[(16, 0, 1)], [(16, 1, 3)], [(16, 0, 1), (16, 1, 2)], [(34, 0, 0)]])


@unittest.skipUnless(os.path.exists(QEMU), 'needs the QEMU of qemu/build.sh')
class Board(unittest.TestCase):
    """The controller's registers, used as QNX's driver does."""
    def setUp(self):
        self.start({**i2c.load({'accelerometer': {}, 'pmic': {}}), (4, 0x10): Blocks()})

    def start(self, chips):
        self.chips = chips; self.dir = tempfile.mkdtemp(); self.old = hostipc.OUT; hostipc.OUT = self.dir
        self.host = i2c.Host(self.chips); self.server = hostipc.listen('i2c'); self.connected = threading.Event()
        def serve():
            try:
                while True:                                                     # a thread each: one that was cut off can hang on Windows
                    conn, _ = self.server.accept(); threading.Thread(target=self.host.serve, args=(conn,), daemon=True).start(); self.connected.set()
            except OSError: pass
        threading.Thread(target=serve, daemon=True).start()
        self.qemu = subprocess.Popen([QEMU, '-M', 'omap5-uevm', '-m', '64', '-accel', 'qtest', '-display', 'none', '-nic', 'none',
                                      '-monitor', 'none', '-serial', 'null', '-audiodev', 'none,id=snd0', '-qtest', 'stdio',
                                      '-chardev', f'socket,id=i2c,{hostipc.qemu_addr("i2c")},reconnect-ms=1000'],
                                     env=dict(os.environ, OMAP5_I2C_PRESET='4:20:10=05'),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        self.assertTrue(self.connected.wait(20)); self.cmd('clock_step 1000'); time.sleep(0.1)

    def tearDown(self):
        self.qemu.kill(); self.qemu.wait(); self.qemu.stdin.close(); self.qemu.stdout.close()
        self.server.close(); hostipc.OUT = self.old; shutil.rmtree(self.dir)

    def cmd(self, line):
        self.qemu.stdin.write(line + '\n'); self.qemu.stdin.flush()
        while not (r := self.qemu.stdout.readline()).startswith('OK'): self.assertTrue(r, 'QEMU ended')
        return r.split()

    def get(self, bus, reg): return int(self.cmd(f'readl {BASE[bus] + reg:#x}')[1], 16)
    def put(self, bus, reg, v): self.cmd(f'writel {BASE[bus] + reg:#x} {v:#x}')

    def wait(self, bus, bits):
        for _ in range(2000):
            if (s := self.get(bus, STAT)) & bits: return s
            time.sleep(0.001)
        self.fail(f'status {s:#x}')

    def xfer(self, bus, addr, n, data=None):
        """one transfer with a stop; the bytes read, or None when not acknowledged"""
        self.put(bus, STAT, 0xffff); self.put(bus, SA, addr); self.put(bus, CNT, n)
        self.put(bus, CON, 0x8403 | (0x200 if data is not None else 0)); out = bytearray()
        for i in range(n):
            s = self.wait(bus, NACK | (RRDY if data is None else XRDY))
            if s & NACK: return None
            if data is None: out.append(self.get(bus, DATA))
            else: self.put(bus, DATA, data[i])
            self.put(bus, STAT, RRDY | XRDY)
        return None if self.wait(bus, NACK | ARDY) & NACK else bytes(out)

    def reg(self, bus, addr, reg, n):
        for _ in range(400):
            if self.xfer(bus, addr, 1, bytes([reg])) is not None and (r := self.xfer(bus, addr, n)) is not None: return r
            time.sleep(0.005)
        self.fail('never acknowledged')

    def test_chips(self):
        self.assertEqual(self.reg(5, 0x53, 0x32, 6), b'\x59\x01\0\0\0\0')         # in Python
        self.assertEqual(self.reg(2, 0x68, 0x0f, 1), b'\xd3')                   # the board model's own gyro
        self.assertEqual(self.reg(1, 0x48, 0xb1, 1), b'\0')
        self.assertIsNotNone(self.xfer(1, 0x48, 2, b'\x23\x30')); self.assertEqual(self.reg(1, 0x48, 0x23, 1), b'\x30')
        self.assertEqual(self.reg(4, 0x20, 0x10, 1), b'\x05')                   # a preset on the bus of a plugin chip
        self.assertEqual(self.reg(4, 0x10, 0x31, 259), Blocks.DATA)
        self.assertIsNotNone(self.xfer(4, 0x10, 23, b'\x20\x00\x14' + bytes(range(20))))
        self.assertEqual(self.chips[4, 0x10].written[0x20], b'\x00\x14' + bytes(range(20)))
        self.chips[4, 0x10].go.clear(); self.assertIsNone(self.xfer(4, 0x10, 1, b'\x20'))         # busy
        self.chips[4, 0x10].go.set(); self.assertEqual(self.reg(4, 0x10, 0x20, 2), b'\x00\x14')

    def test_live_value(self):
        chip = self.chips[5, 0x53]; self.reg(5, 0x53, 0x32, 6); chip.set('y', 1)
        self.assertEqual(self.reg(5, 0x53, 0x34, 2), b'\x59\x01')
        chip.set('fail', True); self.assertIsNone(self.xfer(5, 0x53, 1, b'\x32'))
        chip.set('fail', False); self.assertIsNotNone(self.xfer(5, 0x53, 1, b'\x32'))

    def test_same_as_built_in(self):
        python = i2c.load({'gyro': {}, 'accelerometer': {}}); del self.chips[5, 0x53]
        self.tearDown(); self.start(self.chips)                                 # both sensors by the board model now
        for (bus, addr), first, n in ((2, 0x68), 0xa6, 8), ((2, 0x68), 0x0f, 1), ((5, 0x53), 0x32, 6), ((5, 0x53), 0, 1), ((5, 0x53), 0x30, 1):
            chip = python[bus, addr]; chip.write(bytes([first])); self.assertEqual(self.reg(bus, addr, first, n), chip.read(n))

    def test_on_and_off_while_running(self):
        path = os.path.join(self.dir, 'i2c.json'); control = i2c.Control(self.host, self.dir, watch=True)
        def conf(d):
            with open(path, 'w') as f: json.dump(d, f)
            os.utime(path, (conf.n, conf.n)); conf.n += 1; control.step(); time.sleep(0.1)
        conf.n = 1
        with patch.object(i2c, 'FILE', path), contextlib.redirect_stdout(io.StringIO()) as out:
            conf({'gyro': {'x': 12.5}}); self.assertEqual(self.reg(2, 0x68, 0xa8, 2), b'\x95\x05')
            self.assertEqual(self.reg(4, 0x10, 0x31, 1), b'\0')                  # given back
            gyro = self.host.chips[2, 0x68]; gyro.set('x', 0)
            conf({'gyro': {'x': 5}, 'pmic': {'reset_status': 2}})                # a saved value is for the next start
            self.assertIs(self.host.chips[2, 0x68], gyro); self.assertEqual(self.reg(2, 0x68, 0xa8, 2), b'\0\0')
            self.assertEqual(self.reg(1, 0x48, 0xb1, 1), b'\x02')
            conf({'no_such_chip': {}}); self.assertIn('stay as they were', out.getvalue()); self.assertEqual(len(self.host.chips), 2)
            gyro.set('x', 12.5); conf({'gyro': {'enabled': False}}); self.assertEqual(self.reg(2, 0x68, 0xa8, 2), b'\0\0'); self.assertEqual(self.host.chips, {})

    def table(self):
        control = i2c.Control(self.host, self.dir); open(control.watched, 'w').close()
        for _ in range(100):
            control.transfers(); time.sleep(0.02)
            if os.path.exists(control.log): break
        with open(control.log) as f: return {(r['bus'], r['addr'], r['reg'], r['write']): r for r in json.load(f)}

    def test_table(self):
        self.assertEqual(self.table(), {})
        for _ in range(3): self.xfer(2, 0x68, 1, b'\xa7'); self.xfer(2, 0x68, 2)      # built-in; bit 7 is a flag there
        self.xfer(1, 0x48, 3, b'\x50\x81\x13'); self.xfer(1, 0x48, 1, b'\x23'); self.xfer(1, 0x48, 1)      # in Python
        self.xfer(3, 0x20, 1, b'\x07'); self.xfer(3, 0x20, 1, b'\x08')               # commands: no read follows the first
        self.chips[5, 0x53].set('fail', True); self.xfer(5, 0x53, 1, b'\x32')
        t = self.table()
        def row(*key): return [t[key][k] for k in ('data', 'count', 'failed', 'python', 'refused')]
        self.assertEqual(row(2, 0x68, 0x27, False), ['0f 00', 3, 0, False, False])
        self.assertEqual(row(1, 0x48, 0x50, True), ['81 13', 1, 0, True, False]); self.assertEqual(row(1, 0x48, 0x23, False), ['3f', 1, 0, True, False])
        self.assertEqual(row(3, 0x20, 0x07, True), ['', 1, 0, False, False]); self.assertEqual(row(5, 0x53, 0x32, True), ['', 1, 1, True, True])
        self.assertEqual(len(t), 5)
        for reg in range(200): self.xfer(4, 0x22, 20, bytes([reg]) + bytes(19)); self.xfer(1, 0x22, 2, bytes([reg, 1]))
        t = self.table(); self.assertEqual(len(t), 405); self.assertEqual((t[4, 0x22, 9, True]['len'], len(t[4, 0x22, 9, True]['data'])), (19, 47))

    def test_switched_off_while_asked(self):
        late = {key: self.host.transfer(b'W', *key, 1, 1, b'\0')[0] for key in self.chips if key != (4, 0x10)}
        self.host.fit({}); self.assertEqual(self.host.chips, {}); self.assertEqual(set(late.values()), {b'A'})
        for key in late: self.assertEqual(self.host.transfer(b'W', *key, 1, 1, b'\0')[0], b'A')        # was on its way
        self.assertEqual(self.host.transfer(b'W', 3, 0x11, 1, 1, b'\0')[0], b'N')
        stop = time.time() + 3; chips = i2c.load({'accelerometer': {}}); on = threading.Event()
        def switch():
            while time.time() < stop: self.host.fit(chips if on.is_set() else {}); on.clear() if on.is_set() else on.set(); time.sleep(0.003)
        t = threading.Thread(target=switch); t.start(); n = 0
        while time.time() < stop: self.assertIsNotNone(self.xfer(5, 0x53, 1, b'\x32')); self.assertIsNotNone(self.xfer(5, 0x53, 6)); n += 1
        t.join(); self.assertGreater(n, 100)

    def test_stop_after_a_refusal(self):
        self.chips[5, 0x53].set('fail', True)
        for bus, addr in (5, 0x53), (4, 0x10):                                  # 4:10 is asleep: refuses the first access
            self.assertIsNone(self.xfer(bus, addr, 1, b'\x32')); con = self.get(bus, CON); self.assertEqual(con & 1, 0)
            self.put(bus, STAT, 0xffff); self.put(bus, IE, 0x601f); self.put(bus, CON, con | 2)      # as QNX's driver does
            self.assertEqual(self.get(bus, STAT) & (XRDY | RRDY | BB), 0)        # no new transfer
        self.assertEqual(self.table()[5, 0x53, 0x32, True]['failed'], 1)

    def test_gpio(self):
        datain = 0x48051000 + 0x138                                             # GPIO7
        before = int(self.cmd(f'readl {datain:#x}')[1], 16)
        self.cmd(f'writel {datain - 4:#x} 0xffffffff'); self.chips[5, 0x53].gpio(7, 3, 1); time.sleep(0.2)
        self.assertEqual(int(self.cmd(f'readl {datain:#x}')[1], 16) & 8, 8); self.assertEqual(before & 8, 0)

    def test_slow_chip_and_reset(self):
        chip = self.chips[5, 0x53]; go = threading.Event(); ask = chip.read
        chip.read = lambda n: (go.wait(5), ask(n))[1]
        self.put(5, SA, 0x53); self.put(5, CNT, 1); self.put(5, CON, 0x8403)
        self.assertEqual(self.get(5, STAT) & (BB | NACK | RRDY), BB)            # waiting; the CPU can go on
        self.assertEqual(self.reg(2, 0x68, 0x0f, 1), b'\xd3')                   # and so can the other buses
        self.cmd('clock_step 99000000'); self.assertFalse(self.get(5, STAT) & NACK)
        self.cmd('clock_step 2000000'); self.assertTrue(self.get(5, STAT) & NACK)
        self.assertIsNone(self.xfer(4, 0x10, 1, b'\0'))                         # nothing answers: refused at once
        go.set(); chip.read = ask; time.sleep(0.2)                              # the late answer is dropped
        self.put(5, SYSC, 2); self.assertEqual(self.reg(5, 0x53, 0x00, 1), b'\xe5')

    def test_python_gone(self):
        self.connected.clear(); self.host.conn.shutdown(socket.SHUT_WR); time.sleep(0.2)
        self.chips[5, 0x53].set('y', 1); self.assertEqual(self.reg(5, 0x53, 0x34, 2), b'\0\0')    # the built-in one answers
        for _ in range(50):                                                     # QEMU connects again
            self.cmd('clock_step 100000000')
            if self.connected.wait(0.1): break
        for _ in range(50):                                                     # and learns which chips are in Python
            if self.reg(5, 0x53, 0x34, 2) != b'\0\0': break
            time.sleep(0.1)
        self.assertEqual(self.reg(5, 0x53, 0x34, 2), b'\x59\x01')


if __name__ == '__main__': unittest.main()

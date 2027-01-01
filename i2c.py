#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""i2c.py: I2C chips of the unit written in Python (i2c_chips/*.py).

config/i2c.json says which are fitted, each with its options:

  {"accelerometer": {}, "passthrough": {"adapter": "ch341", "bus": 4, "addr": "0x10"}}

No file: no chips, and nothing changes. run.py gives their addresses to the board model (OMAP5_I2C_PLUGIN), which
passes their transfers to this program. All other addresses stay register files in the board model. Bus numbers are
those of the OMAP5: QNX /dev/i2cN is bus N+1.

  i2c.py            serve the chips (start.sh, synemu.py)
  i2c.py claims     print the addresses, exit status 1 if there are none
  i2c.py values     print what can be set, with starting values, ranges and units
  i2c.py set CHIP NAME VALUE    change one while the unit runs: i2c.py set gyro z 12.5

"set" adds the line "CHIP NAME VALUE" to out/i2c_set; any program can do that. out/i2c_state.json has the current values.
Starting values are options in config/i2c.json; "enabled": false there switches a chip off. Changes made with "set" last until the unit stops.

Messages, both ways: type, bus, address, flags (bytes), sequence, length (16-bit little-endian), data.
  'W' write, 'R' read (length = bytes wanted, no data); flags bit 0: a stop follows
  'A' done (with the data of a read), 'N' not acknowledged: with the bus and sequence of the request
  'G' GPIO input: bus = bank, address = bit, flags = level

A chip has 100 ms to answer. Work that takes longer belongs in a thread: raise Nack until it is done."""
import importlib.util, json, os, socket, struct, sys, threading, time, traceback
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path: sys.path.insert(0, ROOT)
import hostipc

FILE = os.path.join(ROOT, 'config', 'i2c.json')
HEAD = struct.Struct('<4BHH')


class Nack(Exception):
    """The chip does not acknowledge: absent, asleep or busy."""


class Value:
    """Something about a chip that can be set; its type is that of the default (bool, int or float).
    at_start: SYNC reads it only when it starts, so a change needs a restart of the unit."""
    def __init__(self, default, low=None, high=None, unit='', read_only=False, at_start=False, label=''):
        self.default = default; self.low = low; self.high = high; self.unit = unit
        self.read_only = read_only; self.at_start = at_start; self.label = label

    def parse(self, value):
        text = str(value).lower()
        if isinstance(self.default, bool):
            if text not in ('on', 'off', 'true', 'false'): raise ValueError(f'{value} is not on or off')
            return text in ('on', 'true')
        number = int(text, 0) if isinstance(self.default, int) else float(text)
        if not self.low <= number <= self.high: raise ValueError(f'{value} is not in {self.low} to {self.high} {self.unit}'.strip())
        return number

    def describe(self):
        if self.read_only: return f'{self.unit}, read only'
        return 'on or off' if isinstance(self.default, bool) else f'{self.low} to {self.high} {self.unit}'.strip()


class Chip:
    """One slave. Subclasses set bus and addr and override write() and read()."""
    title = about = ''                            # for the I2C page
    bus = addr = None
    host = None                                   # the Host that serves the chip
    values = {}                                   # {name: Value}: options of the chip that can also change while it runs

    def __init__(self, **options):
        self.now = {name: v.default for name, v in self.values.items()}
        for name, value in options.items(): self.assign(name, value)

    def assign(self, name, value):
        if name not in self.values: raise ValueError(f'{type(self).__name__}: no option {name}')
        if self.values[name].read_only: raise ValueError(f'{type(self).__name__}: {name} is read only')
        try: self.now[name] = self.values[name].parse(value)
        except ValueError as e: raise ValueError(f'{type(self).__name__}: {name}: {e}') from None

    def set(self, name, value): self.assign(name, value); self.changed()
    def changed(self): """A value was set."""
    def state(self): return dict(self.now)

    def write(self, data): raise Nack
    def read(self, n): raise Nack
    def stop(self): """The transfer ended with a stop condition (not a repeated start)."""

    def gpio(self, bank, bit, level):
        """Drive a GPIO input of the unit, for example the chip's interrupt line."""
        if self.host: self.host.send(b'G', bank, bit, int(level))


class RegisterChip(Chip):
    """A chip with 8-bit registers: a write sets the register pointer, then stores; both directions count up.
    While its value "fail" (if it has one) is on, it does not answer."""
    regs = {}                                     # initial values; registers not listed read as 0
    pointer_mask = 0xff                           # 0x7f: bit 7 is an auto-increment flag

    def __init__(self, **options):
        super().__init__(**options)
        self.mem = bytearray(256); self.pointer = 0
        for reg, value in self.regs.items(): self.mem[reg] = value
        self.changed()

    def put16(self, reg, number): self.mem[reg:reg + 2] = struct.pack('<h', number)
    def check(self):
        if self.now.get('fail'): raise Nack

    def read_reg(self, reg): return self.mem[reg]
    def write_reg(self, reg, value): self.mem[reg] = value

    def write(self, data):
        self.check()
        if not data: return
        self.pointer = data[0] & self.pointer_mask
        for value in data[1:]:
            self.write_reg(self.pointer, value); self.pointer = (self.pointer + 1) & 0xff

    def read(self, n):
        self.check(); out = bytearray()
        for _ in range(n):
            out.append(self.read_reg(self.pointer)); self.pointer = (self.pointer + 1) & 0xff
        return bytes(out)


def saved():
    """config/i2c.json, with the chips that are switched off ("enabled": false)"""
    try:
        with open(FILE) as f: d = json.load(f)
    except FileNotFoundError: return {}
    if not isinstance(d, dict) or not all(isinstance(v, dict) for v in d.values()):
        raise ValueError(f'{FILE}: expected {{"chip": {{options}}, ...}}')
    return d


def config(conf=None):
    """{chip: options} of the chips that are on"""
    return {name: {k: v for k, v in options.items() if k != 'enabled'}
            for name, options in (saved() if conf is None else conf).items() if options.get('enabled', True)}


def module(name):
    """i2c_chips/<name>.local.py (not in git) or else i2c_chips/<name>.py"""
    full = 'i2c_chips.' + name; path = os.path.join(ROOT, 'i2c_chips', name + '.local.py')
    if full in sys.modules or not os.path.exists(path): return importlib.import_module(full)
    spec = importlib.util.spec_from_file_location(full, path); mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod); sys.modules[full] = mod
    return mod


def load(conf=None):
    """{(bus, addr): chip} of the configured chips; their module has the class CHIP. "name:text" fits it again."""
    chips = {}
    for name, options in (config() if conf is None else conf).items():
        chip = module(name.partition(':')[0]).CHIP(**options)
        key = chip.bus, chip.addr
        if key in chips: raise ValueError(f'{name}: {key[0]}:{key[1]:02x} is taken')
        chip.name = name; chips[key] = chip
    return chips


def claims(chips): return ','.join(f'{bus}:{addr:02x}' for bus, addr in sorted(chips))


class Host:
    """Serves the chips to one QEMU at a time."""
    def __init__(self, chips):
        self.chips = chips; self.conn = None; self.lock = threading.Lock()
        self.busy = threading.Lock()              # a transfer or a change of a value: one at a time
        for chip in chips.values(): chip.host = self

    def send(self, kind, a, b, c, seq=0, data=b''):
        with self.lock:
            if self.conn: self.conn.sendall(HEAD.pack(kind[0], a, b, c, seq, len(data)) + data)

    def transfer(self, kind, bus, addr, flags, n, data):
        """the answer to a request: (b'A' or b'N', data)"""
        chip = self.chips.get((bus, addr))
        if chip is None: return b'N', b''
        try:
            out = b''
            with self.busy:
                if kind == b'R': out = bytes(chip.read(n))[:n].ljust(n, b'\xff')
                else: chip.write(data)
                if flags & 1: chip.stop()
            return b'A', out
        except Nack: return b'N', b''
        except Exception:                         # a faulty chip must not take the others with it
            traceback.print_exc(); return b'N', b''

    def serve(self, conn):
        with self.lock: self.conn = conn
        try:
            with conn, conn.makefile('rb') as f:
                while len(head := f.read(HEAD.size)) == HEAD.size:
                    kind, bus, addr, flags, seq, n = HEAD.unpack(head); kind = bytes([kind])
                    data = f.read(n) if kind == b'W' else b''
                    if kind == b'W' and len(data) < n: break
                    answer, out = self.transfer(kind, bus, addr, flags, n, data)
                    self.send(answer, bus, addr, 0, seq, out)
        except OSError: pass
        finally:
            with self.lock: self.conn = None


class Control:
    """Takes changes from out/i2c_set and writes the values to out/i2c_state.json."""
    def __init__(self, host, folder):
        self.host = host; self.names = {chip.name: chip for chip in host.chips.values()}
        self.orders = os.path.join(folder, 'i2c_set'); self.file = os.path.join(folder, 'i2c_state.json'); self.saved = None
        for path in (self.orders, self.orders + '.work', self.file):   # from before this start
            if os.path.exists(path): os.unlink(path)

    def take(self):
        """like take() in vmcu.py: a writer that opened the file just before the rename has finished 0.2 s later"""
        work = self.orders + '.work'
        try:
            if not os.path.exists(work): os.replace(self.orders, work)
            time.sleep(0.2)
            with open(work, errors='replace') as f: text = f.read()
            os.unlink(work); return text
        except OSError: return ''                 # nothing there, or still open in a writer (Windows)

    def order(self, line):
        try:
            name, value, text = line.split()
            if name not in self.names: raise ValueError('no such chip')
            with self.host.busy: self.names[name].set(value, text)
            print('set', line, flush=True)
        except ValueError as e: print(f'ignored "{line}": {e}', flush=True)

    def save(self):
        with self.host.busy: state = {name: chip.state() for name, chip in self.names.items()}
        if state == self.saved: return
        try:
            with open(self.file + '.new', 'w') as f: json.dump(state, f)
            os.replace(self.file + '.new', self.file); self.saved = state
        except OSError: pass                      # open in a reader (Windows): next time

    def step(self):
        for line in self.take().splitlines():
            if line.strip(): self.order(line.strip())
        self.save()

    def run(self):
        while True: self.step(); time.sleep(0.1)


def print_values(chips):
    for chip in chips.values():
        for name, v in chip.values.items(): print(f'{chip.name} {name} = {chip.state()[name]}  ({v.describe()})')


def send_order(chips, words):
    """checks the change, then leaves it for the running i2c.py"""
    if len(words) != 3: return 'usage: i2c.py set CHIP NAME VALUE'
    chip = next((c for c in chips.values() if c.name == words[0]), None)
    if chip is None: return f'{words[0]} is not in config/i2c.json'
    try: chip.set(*words[1:])
    except ValueError as e: return str(e)
    path = os.path.join(hostipc.OUT, 'i2c_set')
    if not os.path.isdir(hostipc.OUT): return 'the unit is not running'
    with open(path, 'a') as f: f.write(' '.join(words) + '\n')
    for _ in range(20):
        time.sleep(0.1)
        if not os.path.exists(path): return 0
    os.unlink(path); return 'not taken: the unit is not running with Python chips'


def main():
    chips = load()
    if sys.argv[1:] == ['claims']: print(claims(chips)); return 0 if chips else 1
    if sys.argv[1:] == ['values']: print_values(chips); return 0
    if sys.argv[1:2] == ['set']: return send_order(chips, sys.argv[2:])
    if sys.argv[1:]: return __doc__
    if not chips: print('no chips in config/i2c.json'); return 0
    host = Host(chips); server = hostipc.listen('i2c')
    threading.Thread(target=Control(host, hostipc.OUT).run, daemon=True).start()
    print('serving', claims(chips), flush=True)
    while True:
        conn, _ = server.accept()
        if conn.family == socket.AF_INET: conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print('QEMU connected', flush=True); host.serve(conn); print('QEMU gone', flush=True)


if __name__ == '__main__':
    sys.modules['i2c'] = sys.modules['__main__']  # chips import i2c: one set of classes
    sys.exit(main())

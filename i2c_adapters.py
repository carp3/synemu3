#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""i2c_adapters.py: real I2C buses on this computer, for i2c_chips/passthrough.py.

  ch341    a CH341A in I2C mode (USB 1a86:5512), through libusb. Option speed: 20, 100, 400 or 750 kHz.
  linux    any bus Linux has a driver for. Option device: /dev/i2c-N.

Another bridge (FT260, MCP2221, ...) is one more class in ADAPTERS, with the constructor's options as keywords and:
  write(addr, data)   start, address, data      raise Nack if the chip refuses (after a stop), OSError if the adapter
  read(addr, n)       start, address, n bytes   fails; the next call then opens it again
  stop()              stop condition; without it the next write or read is a repeated start
The constructor must not touch the hardware: run.py makes the objects too.

Check the voltage of SDA and SCL before you connect a chip: some CH341A boards drive them with 5 V.

  i2c_adapters.py ch341 [OPTION=VALUE ...]    list the addresses that answer"""
import ctypes, ctypes.util, functools, os, sys
from i2c import Nack


class Ch341:
    VID, PID, OUT, IN, PACKET = 0x1a86, 0x5512, 0x02, 0x82, 32
    STREAM, END, START, STOP, WRITE, READ, SPEED = 0xaa, 0x00, 0x74, 0x75, 0x80, 0xc0, 0x60
    SPEEDS = {20: 0, 100: 1, 400: 2, 750: 3}
    TIMEOUT_MS = 50

    def __init__(self, speed=100):
        if speed not in self.SPEEDS: raise ValueError(f'ch341: speed {speed} is not one of {list(self.SPEEDS)}')
        self.speed = self.SPEEDS[speed]; self.usb = self.handle = None; self.started = False

    def open(self):
        if not self.usb: self.usb = libusb()
        self.handle = self.usb.libusb_open_device_with_vid_pid(None, self.VID, self.PID)
        if not self.handle: raise OSError('no CH341A in I2C mode (USB 1a86:5512), or no permission to open it')
        try:
            self.check(self.usb.libusb_claim_interface(self.handle, 0)); self.command([self.SPEED | self.speed])
        except OSError: self.close(); raise

    def close(self):
        if self.handle: self.usb.libusb_close(self.handle)
        self.handle = None; self.started = False

    def check(self, error):
        if error < 0: raise OSError('ch341: ' + self.usb.libusb_error_name(error).decode())

    def bulk(self, endpoint, buf):
        done = ctypes.c_int()
        self.check(self.usb.libusb_bulk_transfer(self.handle, endpoint, buf, len(buf), ctypes.byref(done), self.TIMEOUT_MS))
        return done.value

    def command(self, command, answer=0):
        """one packet of I2C commands; the bytes it returns"""
        self.bulk(self.OUT, ctypes.create_string_buffer(bytes([self.STREAM, *command, self.END]), len(command) + 2))
        out = b''
        while len(out) < answer:
            buf = ctypes.create_string_buffer(self.PACKET); n = self.bulk(self.IN, buf)
            if not n: raise OSError('ch341: short answer')
            out += buf.raw[:n]
        return out

    def send(self, data, start=False):
        """WRITE with length 0 sends one byte and returns its status: bit 7 set = not acknowledged."""
        step = (self.PACKET - 3) // 2
        for i in range(0, len(data), step):
            part = data[i:i + step]; command = [self.START] if start and not i else []
            for byte in part: command += [self.WRITE, byte]
            if any(status & 0x80 for status in self.command(command, len(part))): self.stop(); raise Nack

    def begin(self, address):
        if not self.handle: self.open()
        self.started = True; self.send([address], start=True)

    def guard(f):
        @functools.wraps(f)
        def call(self, *args):
            try: return f(self, *args)
            except OSError: self.close(); raise             # unplugged: open it again next time
        return call

    @guard
    def write(self, addr, data): self.begin(addr << 1); self.send(data)

    @guard
    def read(self, addr, n):
        self.begin(addr << 1 | 1); out = b''
        while len(out) < n:
            part = min(n - len(out), self.PACKET)
            last = len(out) + part == n                     # READ with length 0: one byte, not acknowledged
            command = ([self.READ | part - last] if part - last else []) + ([self.READ] if last else [])
            out += self.command(command, part)
        return out

    @guard
    def stop(self):
        if self.started: self.started = False; self.command([self.STOP])


def libusb():
    for name in (ctypes.util.find_library('usb-1.0'), '/opt/homebrew/lib/libusb-1.0.dylib', '/usr/local/lib/libusb-1.0.dylib',
                 'libusb-1.0.so.0', 'libusb-1.0.dll'):
        try: lib = ctypes.CDLL(name) if name else None
        except OSError: continue
        if lib: break
    else: raise OSError('libusb-1.0 not found')
    handle = ctypes.c_void_p
    lib.libusb_open_device_with_vid_pid.argtypes = [handle, ctypes.c_uint16, ctypes.c_uint16]
    lib.libusb_open_device_with_vid_pid.restype = handle
    lib.libusb_claim_interface.argtypes = [handle, ctypes.c_int]
    lib.libusb_close.argtypes = [handle]; lib.libusb_close.restype = None
    lib.libusb_error_name.restype = ctypes.c_char_p
    lib.libusb_bulk_transfer.argtypes = [handle, ctypes.c_ubyte, ctypes.c_char_p, ctypes.c_int, ctypes.POINTER(ctypes.c_int),
                                         ctypes.c_uint]
    if lib.libusb_init(None) < 0: raise OSError('libusb does not start')
    return lib


class LinuxMessage(ctypes.Structure):
    _fields_ = [('addr', ctypes.c_uint16), ('flags', ctypes.c_uint16), ('len', ctypes.c_uint16), ('buf', ctypes.c_char_p)]


class LinuxTransfer(ctypes.Structure):
    _fields_ = [('msgs', ctypes.POINTER(LinuxMessage)), ('nmsgs', ctypes.c_uint32)]


class Linux:
    """The kernel takes whole transactions: a write waits here for its stop, or for the read after a repeated start."""
    I2C_RDWR, READ = 0x0707, 1
    NO_ANSWER = 6, 110, 121                                 # ENXIO, ETIMEDOUT, EREMOTEIO on Linux

    def __init__(self, device): self.device = device; self.fd = None; self.pending = []

    def transfer(self, messages):
        import fcntl
        if self.fd is None: self.fd = os.open(self.device, os.O_RDWR)
        msgs = (LinuxMessage * len(messages))(*[LinuxMessage(a, flags, n, ctypes.cast(buf, ctypes.c_char_p))
                                                for a, flags, n, buf in messages])
        try: fcntl.ioctl(self.fd, self.I2C_RDWR, LinuxTransfer(msgs, len(msgs)))
        except OSError as e:
            if e.errno in self.NO_ANSWER: raise Nack from None
            os.close(self.fd); self.fd = None; raise

    def write(self, addr, data):
        self.pending.append((addr, 0, len(data), ctypes.create_string_buffer(bytes(data), max(len(data), 1))))

    def read(self, addr, n):
        buf = ctypes.create_string_buffer(n); messages, self.pending = self.pending + [(addr, self.READ, n, buf)], []
        self.transfer(messages); return buf.raw

    def stop(self):
        messages, self.pending = self.pending, []
        if messages: self.transfer(messages)


ADAPTERS = {'ch341': Ch341, 'linux': Linux}


@functools.lru_cache(maxsize=None)
def adapter(name, **options):
    """one object per adapter, shared by the chips on it"""
    if name not in ADAPTERS: raise ValueError(f'adapter {name}: expected one of {", ".join(ADAPTERS)}')
    return ADAPTERS[name](**options)


def options(words):
    """{"speed": 400} from ["speed=400"]"""
    pairs = (word.partition('=')[::2] for word in words)
    return {key: int(value) if value.isdigit() else value for key, value in pairs}


def answers(bus, addr):
    for _ in range(2):                                      # the first access only wakes some chips
        try: bus.write(addr, b''); bus.stop(); return True
        except Nack: pass
    return False


def main():
    if len(sys.argv) < 2: sys.exit(__doc__)
    try: bus = adapter(sys.argv[1], **options(sys.argv[2:])); found = [a for a in range(0x08, 0x78) if answers(bus, a)]
    except (OSError, TypeError, ValueError) as e: sys.exit(str(e))
    print('answering:', ' '.join(f'0x{a:02x}' for a in found) or 'nothing')


if __name__ == '__main__': main()

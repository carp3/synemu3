#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""bluetooth.py: the Bluetooth half of the unit's WiLink 8 chip, at the other end of the board model's UART5
(omap5-bt.c in the QEMU patch, endpoint "bt"). The unit talks HCI over it, as "H4": a type byte (1 command, 2 data,
3 voice data, 4 event), then the packet.

  bluetooth.py                    a chip with nobody in range: the unit's Bluetooth works and finds no phone
  bluetooth.py --adapter 0        (Linux) this computer's Bluetooth adapter hci0: real phones can pair with the unit.
                                  Needs root (CAP_NET_ADMIN) and the adapter for itself (bluetoothd stopped).

In both cases TI's own commands (the driver's patch script, opcode group 0x3F) are answered here: other chips do not
know them. Calls have no sound yet: the unit takes it from the chip's PCM lines, not from this link."""
import argparse, os, select, socket, struct, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hostipc

COMMAND, DATA, VOICE, EVENT = 1, 2, 3, 4
TI_GPS = 0x09                              # TI's "shared transport": the unit also sends its GPS chip commands down this line
TI_SLEEP = (0x30, 0x31, 0x32, 0x33)        # TI's sleep protocol, single bytes; 0x32 (wake up?) is answered with 0x33
COMMAND_COMPLETE, COMMAND_STATUS, VENDOR_EVENT = 0x0E, 0x0F, 0xFF
TI_GROUP = 0x3F
TI_ROM = 0xFE1F                            # asks for the chip's ROM version, which picks the patch script
ROM_ANSWER = bytes((10, 28)) + bytes(8)                          # 10.0.28, the WL1873's
# What the unit reads from the chip. Version: Bluetooth 4.1 (7), manufacturer Texas Instruments (13).
READ_VERSION = 0x1001
VERSION = struct.pack('<BHBHH', 7, 0x0A1C, 7, 13, 0xB11C)
ADDRESS = bytes.fromhex('4e5953000002')                          # 02:00:00:53:59:4E, a made-up address; sent backwards
FEATURES = bytes.fromhex('fffe2dfedbff7b87')
ANSWERS = {READ_VERSION: VERSION,
           0x1003: FEATURES,                                     # local supported features
           0x1004: bytes((1, 1)) + bytes(8),                     # extended features, page 1 of 1
           0x1005: struct.pack('<HBHH', 1021, 180, 10, 4),       # buffers: data size, voice size, how many of each
           0x1009: ADDRESS,
           0x0C17: struct.pack('<H', 0x2000),                    # page timeout
           0x0C23: bytes(3),                                     # class of device
           0x0C44: bytes(1),                                     # inquiry mode
           0x0C58: bytes(1),                                     # inquiry response transmit power
           0x0C5A: bytes(1)}                                     # erroneous data reporting
RESET, HOST_FLOW_CONTROL, HOST_BUFFER_SIZE = 0x0C03, 0x0C31, 0x0C33
INQUIRY, INQUIRY_COMPLETE = 0x0401, 0x01
CREATE_CONNECTION, CONNECTION_COMPLETE, DISCONNECTION_COMPLETE = 0x0405, 0x03, 0x05
FIRST, MORE = 0x2000, 0x1000                # flags of a data packet: the first part of a message, a further part
NAME_REQUEST, NAME_COMPLETE = 0x0419, 0x07
REMOTE_VERSION, REMOTE_VERSION_COMPLETE = 0x041D, 0x0C
PAGE_TIMEOUT = 4                                                 # error code: the other device did not answer


def log(*a):
    print('[bt]', *a, flush=True)


def packet_length(b):
    """length of the packet at the start of b; 0: more bytes needed, -1: not a packet"""
    kind = b[0]
    if kind in TI_SLEEP: return 1
    head = {COMMAND: 4, VOICE: 4, DATA: 5, EVENT: 3, TI_GPS: 4}.get(kind)
    if not head: return -1
    if len(b) < head: return 0
    size = struct.unpack_from('<H', b, head - 2)[0] if kind in (DATA, TI_GPS) else b[head - 1]
    return head + size


def event(code, body):
    return bytes((EVENT, code, len(body))) + body


def complete(op, values=b'', status=0):
    return event(COMMAND_COMPLETE, struct.pack('<BHB', 1, op, status) + values)


def started(op):
    return event(COMMAND_STATUS, struct.pack('<BBH', 0, 1, op))


def failed_connection(address, status=PAGE_TIMEOUT):
    return event(CONNECTION_COMPLETE, struct.pack('<BH', status, 0) + address + b'\1\0')


def version_of_nobody():
    """After a connection that failed the unit still asks for the other side's version, with the handle of the failure, and
    does nothing more until it has one. An adapter gives such a failure the handle 0xFFFF and refuses the question."""
    return [started(REMOTE_VERSION), event(REMOTE_VERSION_COMPLETE, struct.pack('<BH', 0, 0) + VERSION[3:])]


class Alone:
    """the chip with no other device in range"""
    socket = None

    def __init__(self):
        self.restart()

    def restart(self):
        self.later = []                                          # (time, event)

    def take(self, packet):
        """a packet from the unit -> events for it"""
        if packet[0] != COMMAND: return []
        op, = struct.unpack_from('<H', packet, 1); par = packet[4:]
        if op == INQUIRY: self.after(1.28 * (par[3] if len(par) > 3 else 8), event(INQUIRY_COMPLETE, b'\0'))
        elif op == CREATE_CONNECTION: self.after(5, failed_connection(par[:6]))
        elif op == NAME_REQUEST: self.after(5, event(NAME_COMPLETE, bytes((PAGE_TIMEOUT,)) + par[:6] + bytes(248)))
        elif op == REMOTE_VERSION: return version_of_nobody()
        else: return [complete(op, ANSWERS.get(op, b''))]
        return [started(op)]

    def after(self, seconds, e):
        self.later.append((time.monotonic() + seconds, e))

    def due(self):
        now = time.monotonic(); e = [e for t, e in self.later if t <= now]
        self.later = [x for x in self.later if x[0] > now]
        return e


class Joiner:
    """Joins the parts of a message from the phone into one data packet, as large as the unit says it takes. Phones send
    their music in small parts (a Galaxy S25: 344 bytes), and each packet costs the unit nearly the same time."""

    def __init__(self):
        self.limit = 0                                           # until the unit tells its buffer size: pass on as is
        self.counted = False                                     # the unit counts packets (flow control): the same
        self.parts = {}                                          # connection handle -> [flags, data]

    def command(self, op, packet):
        if op == RESET: self.__init__()
        elif op == HOST_BUFFER_SIZE and len(packet) >= 6: self.limit, = struct.unpack_from('<H', packet, 4)
        elif op == HOST_FLOW_CONTROL and len(packet) >= 5: self.counted = packet[4] != 0

    def flush(self, handle):
        flags, data = self.parts.pop(handle, (0, b''))
        return [struct.pack('<BHH', DATA, handle | flags, len(data)) + data] if data else []

    def data(self, p):
        """a data packet of the adapter -> packets for the unit"""
        if len(p) < 5: return [p]
        word, = struct.unpack_from('<H', p, 1)
        handle, flags, data = word & 0x0FFF, word & 0xF000, p[5:]
        if not self.limit or self.counted: return self.flush(handle) + [p]
        out = []
        if flags & 0x3000 != MORE: out = self.flush(handle)      # a new message; the last one was not complete
        elif handle not in self.parts: return [p]
        have = self.parts.get(handle)
        if have and len(have[1]) + len(data) > self.limit: out += self.flush(handle); have = None
        if have: have[1] += data
        else: self.parts[handle] = have = [flags, data]
        whole = struct.unpack_from('<H', have[1])[0] + 4 if have[0] & 0x3000 != MORE and len(have[1]) >= 4 else 0
        return out + (self.flush(handle) if len(have[1]) >= whole else [])


class Adapter:
    """a Bluetooth adapter of this computer, through Linux's HCI user channel (exclusive, no bluetoothd)"""
    HCI_CHANNEL_USER = 1

    def __init__(self, n):
        if not hasattr(socket, 'AF_BLUETOOTH'): sys.exit('bluetooth.py: this Python has no Bluetooth sockets (Linux only)')
        self.socket = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_RAW, socket.BTPROTO_HCI)
        for i in range(20):                                      # busy as long as bluetoothd has it switched on
            try: self.bind(n); break
            except OSError as e:
                if i == 19: sys.exit(f'bluetooth.py: adapter hci{n}: {e.strerror}' + (' (is bluetoothd stopped?)' if e.errno == 16 else ''))
                time.sleep(0.5)
        self.dropped = 0
        self.failed = False                                      # the last connection attempt
        self.joiner = Joiner()
        log(f'using adapter hci{n}')

    def bind(self, n):
        """Python's bind() knows only the raw channel, so the C library's is used: struct sockaddr_hci"""
        import ctypes
        a = struct.pack('=HHH', socket.AF_BLUETOOTH, n, self.HCI_CHANNEL_USER)
        if ctypes.CDLL(None, use_errno=True).bind(self.socket.fileno(), a, len(a)):
            e = ctypes.get_errno(); raise OSError(e, os.strerror(e))

    def restart(self):
        """For another start of the unit: hang up on the phone. It would go on sending its music to a unit that knows
        nothing of the connection."""
        self.failed = False
        self.joiner = Joiner()
        try:
            self.socket.send(struct.pack('<BHB', COMMAND, RESET, 0))
            end = time.monotonic() + 3
            while select.select([self.socket], [], [], max(0, end - time.monotonic()))[0]:
                p = self.socket.recv(4096)
                if p[:2] == bytes((EVENT, COMMAND_COMPLETE)) and p[4:6] == struct.pack('<H', RESET): return
            log('the adapter does not answer a reset')
        except OSError as e: log(f'adapter: {e.strerror}')

    def take(self, packet):
        if packet[0] == COMMAND and len(packet) >= 6:
            op, handle = struct.unpack_from('<HxH', packet, 1)
            if op == REMOTE_VERSION and not handle and self.failed:
                self.failed = False
                return version_of_nobody()
        if packet[0] == COMMAND: self.joiner.command(struct.unpack_from('<H', packet, 1)[0], packet)
        self.socket.send(packet)
        return []

    def due(self):
        return []

    def read(self):
        """a packet of the adapter -> packets for the unit"""
        p = self.socket.recv(4096)
        if not p: return []
        if p[0] == DATA: return self.joiner.data(p)
        if p[0] == VOICE or p[0] == EVENT and p[1] == VENDOR_EVENT:        # not for this unit
            self.dropped += 1
            return []
        if p[0] == EVENT and p[1] == COMMAND_COMPLETE and len(p) >= 7:
            op, status = struct.unpack_from('<HB', p, 4)
            if op == READ_VERSION and not status: return [complete(op, VERSION)]
            if status == 1:                                      # "unknown command": the WiLink knows it, the unit insists
                log(f'command {op:04x} is unknown to the adapter: reported as done')
                return [p[:6] + b'\0' + p[7:]]
        if p[0] == EVENT and p[1] == DISCONNECTION_COMPLETE and len(p) >= 6:
            self.joiner.parts.pop(struct.unpack_from('<H', p, 4)[0] & 0x0FFF, None)
        if p[0] == EVENT and p[1] == CONNECTION_COMPLETE and len(p) >= 14:
            self.failed = p[3] != 0
            if self.failed: return [failed_connection(p[6:12], p[3])]
        return [p]


def serve(unit, chip, trace):
    """until the unit is gone"""
    buf = b''; counts = {}; seen = set()
    def answer(packets):
        for p in packets:
            if trace: log('<', p[:40].hex())
            unit.sendall(p)
    while True:
        r, _, _ = select.select([unit] + ([chip.socket] if chip.socket else []), [], [], 0.25)
        answer(chip.due())
        if chip.socket in r and chip.socket: answer(chip.read())
        if unit not in r: continue
        d = unit.recv(65536)
        if not d: return counts
        buf += d
        while buf:
            n = packet_length(buf)
            if n < 0:
                log(f'not a packet: {buf[:16].hex()}'); buf = buf[1:]; continue
            if not n or n > len(buf): break
            p, buf = buf[:n], buf[n:]
            counts[p[0]] = counts.get(p[0], 0) + 1
            if trace: log('>', p[:40].hex())
            if p[0] in TI_SLEEP:
                if p[0] == 0x32: unit.sendall(b'\x33')
            elif p[0] == TI_GPS: pass
            elif p[0] == COMMAND and struct.unpack_from('<H', p, 1)[0] >> 10 == TI_GROUP:
                op, = struct.unpack_from('<H', p, 1)
                answer([complete(op, ROM_ANSWER if op == TI_ROM else b'')])
            else:
                if p[0] == COMMAND:
                    op, = struct.unpack_from('<H', p, 1)
                    if op not in seen: seen.add(op); log(f'command {op:04x}')
                answer(chip.take(p))


def main():
    ap = argparse.ArgumentParser(description='The Bluetooth chip of the emulated unit')
    ap.add_argument('--adapter', type=int, metavar='N', help="Linux: use this computer's adapter hciN")
    ap.add_argument('--trace', action='store_true', help='log every packet (first 40 bytes)')
    a = ap.parse_args()
    chip = Alone() if a.adapter is None else Adapter(a.adapter)
    while True:
        try: unit = hostipc.connect('bt')
        except OSError: time.sleep(0.2); continue                # QEMU is not up yet
        log('connected to the unit')
        try: counts = serve(unit, chip, a.trace)
        except OSError as e: counts = e
        log('the unit is gone', counts)
        chip.restart()
        time.sleep(0.5)


if __name__ == '__main__':
    main()

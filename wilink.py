#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Stand-in for the TI WiLink 8 (WL18xx) Wi-Fi chip of the SYNC 3 APIM.

The QEMU board model puts an SDIO card on MMC3 and forwards its chip accesses
here, over out/wifi.sock. This file answers them like the chip would, so the firmware's own driver
(devnp-ti18xx_omap5.so) and Wi-Fi stack run unchanged.

Socket protocol (little endian), header = u8 type, u8 fn, u8 flags, u8 0, u32 addr, u32 len:
  from QEMU: 1 READ  -> answer 0x81 header + len bytes
             2 WRITE + len bytes -> answer 0x82 header
             3 RESET -> answer 0x83 header
  to QEMU at any time: 0x10 IRQ, fn = asserted (1) or deasserted (0)
flags bit 0: incrementing address (CMD53), bit 1: CMD52 (single byte).

Only the Python standard library is used.
"""
import argparse, json, os, socket, struct, time
from collections import deque
from pathlib import Path

from wifi_ap import CHANNEL, load_access_points

HERE = Path(__file__).resolve().parent
OUT = HERE / 'out'
HDR = struct.Struct('<BBBBII')
READ, WRITE, RESET, IRQ, READ_OK, WRITE_OK, RESET_OK = 1, 2, 3, 0x10, 0x81, 0x82, 0x83


def log(*a):
    print('[wilink] %8.3f' % (time.time() - T0), *a, flush=True)


# Chip address map (WL18xx, as in Linux drivers/net/wireless/ti/wl18xx/reg.h)
REGS = 0x00800000
CHIP_ID_B = REGS + 0x1542C
CHIP_ID = 0x06030111                         # WL185x/WL1837 PG2.0

# Power-on values of the chip's top-level registers (WL18xx TOP block at 0xA00000). The driver reads them in its
# pre-boot step ("Working on a 185x board", then the platform, RDL, PG and clock checks).
TOP_DEFAULTS = {
    0xA0E3E0: 5,                             # platform detection: the driver accepts 5 or 6
    0xA02614: 4 << 8,                        # fuse data 2/3: RDL 4 (2.4 GHz MIMO, the WL1837 kind)
    0xA0260C: 2 << 4,                        # fuse data 1/3: PG version 2, ROM 0
    0xA020A4: 5 << 16,                       # primary clock detect (u16 at 0xA020A6): 5 = 26 MHz
}
FUSE_BD_ADDR_1 = 0xA02602                    # MAC: NIC (24 bits) | OUI low byte << 24
FUSE_BD_ADDR_2 = 0xA02606                    # MAC: OUI high 16 bits


def mac_address():
    """A stable, locally administered MAC for the emulated chip (kept in out/wilink.json)."""
    f = OUT / 'wilink.json'
    try:
        cfg = json.loads(f.read_text())
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get('mac'):
        cfg['mac'] = '02:53:33:' + ':'.join('%02x' % b for b in os.urandom(3))
        OUT.mkdir(exist_ok=True)
        f.write_text(json.dumps(cfg, indent=1) + '\n')
    return bytes(int(x, 16) for x in cfg['mac'].split(':'))


# Interrupt block (as in Linux wlcore/wl18xx): pending bits, mask, acknowledge
ECPU_CONTROL = REGS + 0x02004                # chip CPU control: the driver writes it to start the firmware
INTR_MASK = REGS + 0x050DC
INTR_NO_CLEAR = REGS + 0x050E8               # pending, read without clearing
INTR_ACK = REGS + 0x050F0                    # write 1 to clear
INTR_CLEAR = REGS + 0x050F8                  # pending, cleared by the read
INTR_TRIG_H = REGS + 0x05078                # host -> firmware doorbells
TRIG_CMD, TRIG_EVENT_ACK = 1 << 28, 1 << 29
INTR_WATCHDOG, INTR_INIT_COMPLETE, INTR_EVENT_A, INTR_EVENT_B, INTR_CMD_COMPLETE, INTR_HW_AVAILABLE, INTR_DATA = \
    1, 2, 4, 8, 0x10, 0x20, 0x40

# Mailboxes. The firmware publishes their addresses in two scratch-pad registers; they lie in the "mem2" window
# (0xB00404, 4 KiB) that the driver maps while running.
SCR_PAD0 = REGS + 0x154EC                    # command mailbox address
SCR_PAD1 = REGS + 0x154F0                    # event mailbox address (two mailboxes of EVENT_MBOX_SIZE)
CMD_MBOX = 0xB00404
EVENT_MBOX = 0xB00C04
EVENT_MBOX_SIZE = 180
EVENT_SCAN_COMPLETE = 1 << 8
EVENT_REG_DOMAIN_COMPLETE = 1 << 19        # WL18xx DFS channel configuration completed
# Version the firmware reports in its static data. It matches the firmware_ti18xx.bin of NU5T-14G381-AD.
FW_VERSION = b'Rev 8.9.0.0.79'
ACX_EVENT_MAILBOX_MASK = 0x11

# SDIO function 2 host window: partition registers and the sleep (ELP) register
PART_REGS = 0x1FFC0                          # size0, start0, size1, start1, size2, start2, start3
ELP_CTRL = 0x1FFFC                           # written through function 0 by the TI driver
ELP_WAKE = 1 << 0
ELP_WLAN_READY = 1 << 1
RX_FIFO = 0xC00018
RX_SLOTS = 32
RX_BLOCK_SIZE = 256
RX_CLASS_BEACON = 4                        # beacon or probe response
RX_SCAN_RESULT = 4 << 3                     # one-shot scan tag in the QNX RX status byte
RX_DESCRIPTOR = struct.Struct('<HBBBBbBIBBBB')


class Chip:
    """WL18xx as seen from the host bus. Host addresses are translated through the four partitions the driver
    programs at 0x1FFC0 into chip addresses; chip memory is sparse."""

    def __init__(self, trace):
        self.trace = trace
        self.pages = {}                      # chip address >> 12 -> bytearray(4096)
        self.part = [0] * 8                  # raw partition registers
        self.elp = 0
        self.sock = None
        self.pending = 0                     # interrupt bits
        self.mask = 0xffffffff
        self.line = False                    # whether the active-low GPIO interrupt is asserted
        self.running = False
        self.events = deque()
        self.event_mask = 0xffffffff
        self.next_event_slot = 0
        self.active_event_slot = None
        self.command_event = None
        self.roles = set()
        self.rx_count = 0
        self.rx_descriptors = [0] * RX_SLOTS
        self.rx_fifo = bytearray()
        self.last_read = None
        self.last_part = None
        for a, v in TOP_DEFAULTS.items():
            self.wr32(a, v)
        self.mac = mac_address()
        oui = int.from_bytes(self.mac[:3], 'big')
        nic = int.from_bytes(self.mac[3:], 'big')
        self.wr32(FUSE_BD_ADDR_1, nic | (oui & 0xff) << 24)
        self.mem_write(FUSE_BD_ADDR_2, struct.pack('<H', oui >> 8))

    # --- chip memory ---
    def mem_read(self, a, n):
        out = bytearray()
        while n:
            pg = self.pages.get(a >> 12)
            k = min(n, 0x1000 - (a & 0xfff))
            out += pg[a & 0xfff:(a & 0xfff) + k] if pg else bytes(k)
            a += k; n -= k
        return bytes(out)

    def mem_write(self, a, data):
        i = 0
        while i < len(data):
            pg = self.pages.setdefault(a >> 12, bytearray(0x1000))
            k = min(len(data) - i, 0x1000 - (a & 0xfff))
            pg[a & 0xfff:(a & 0xfff) + k] = data[i:i + k]
            a += k; i += k

    def rd32(self, a): return struct.unpack('<I', self.mem_read(a, 4))[0]
    def wr32(self, a, v): self.mem_write(a, struct.pack('<I', v & 0xffffffff))

    # --- host window ---
    def translate(self, h):
        p = self.part
        s0, a0, s1, a1, s2, a2, a3 = p[0], p[1], p[2], p[3], p[4], p[5], p[6]
        if h < s0: return a0 + h
        if h < s0 + s1: return a1 + h - s0
        if h < s0 + s1 + s2: return a2 + h - s0 - s1
        return a3 + h - s0 - s1 - s2

    def reg_read(self, a):
        """Hook for registers with behaviour; returns None for plain memory."""
        if a == CHIP_ID_B: return CHIP_ID
        if a == INTR_NO_CLEAR: return self.pending
        if a == INTR_MASK: return self.mask
        if a == INTR_CLEAR:
            v = self.pending
            self.pending = 0
            self.update_irq()
            return v
        return None

    def reg_write(self, a, v):
        """Hook for registers with side effects; returns True if handled."""
        if a == INTR_ACK:
            self.pending &= ~v
            self.update_irq()
            return True
        if a == INTR_MASK:
            self.mask = v
            self.update_irq()
            return True
        if a == INTR_TRIG_H:
            if v & TRIG_CMD:
                self.command()
            if v & TRIG_EVENT_ACK:
                self.event_ack()
            return True
        if a == ECPU_CONTROL:
            self.wr32(a, v)
            if v & 1 and not self.running:   # firmware started
                self.running = True
                self.firmware_started()
            return True
        return False

    # --- firmware behaviour ---
    def firmware_started(self):
        log('firmware started')
        self.wr32(SCR_PAD0, CMD_MBOX)
        self.wr32(SCR_PAD1, EVENT_MBOX)
        # Static data in the command mailbox, read once by the driver (Linux: struct wl1271_static_data):
        # MAC, 2 bytes padding, firmware version (32 bytes), hardware version, TX power table
        # The QNX driver reads the static address least-significant octet first.
        static = self.mac[::-1] + bytes(2) + FW_VERSION.ljust(32, b'\0') + struct.pack('<I', 0)
        self.mem_write(CMD_MBOX, static.ljust(84, b'\0'))
        self.raise_intr(INTR_INIT_COMPLETE)

    # Command mailbox: header u16 id, u16 status, then parameters. The firmware sets status 1 (success),
    # fills in any answer and raises CMD_COMPLETE.
    CMD_STATUS_SUCCESS = 1
    CMD_STATUS_INVALID_PARAM = 14

    def command(self):
        cid = int.from_bytes(self.mem_read(CMD_MBOX, 2), 'little')
        handler = getattr(self, 'cmd_%d' % cid, None)
        detail = ''
        if cid in (1, 2):
            acx = int.from_bytes(self.mem_read(CMD_MBOX + 4, 2), 'little')
            detail = f', ACX {acx:#04x}'
        log(f'command {cid}{detail}' + ('' if handler else ' (no handler)'))
        status = self.CMD_STATUS_SUCCESS
        if handler:
            status = handler() or status
        self.mem_write(CMD_MBOX + 2, struct.pack('<H', status))
        self.raise_intr(INTR_CMD_COMPLETE)

    def cmd_2(self):
        acx, length = struct.unpack('<HH', self.mem_read(CMD_MBOX + 4, 4))
        if acx == ACX_EVENT_MAILBOX_MASK and length >= 4:
            self.event_mask = self.rd32(CMD_MBOX + 8)

    def cmd_7(self):
        role_id = self.mem_read(CMD_MBOX + 4, 1)[0]
        if role_id not in self.roles:
            return self.CMD_STATUS_INVALID_PARAM
        access_points = []
        if not self.event_mask & EVENT_SCAN_COMPLETE and not self.rx_fifo:
            try:
                access_points = load_access_points()
            except (OSError, ValueError, KeyError, TypeError) as exc:
                log(f'unable to load access points: {type(exc).__name__}')
            for access_point in access_points:
                self.queue_beacon(access_point)
        self.complete_with_event(EVENT_SCAN_COMPLETE, bytes([len(access_points)]))

    def cmd_39(self):
        # The QNX driver allocates the ID before enabling its role.
        self.roles.add(self.mem_read(CMD_MBOX + 4, 1)[0])

    def cmd_40(self):
        self.roles.discard(self.mem_read(CMD_MBOX + 4, 1)[0])

    def cmd_60(self):
        # Send completion after the driver fetches the command response. The
        # regulatory-domain callback resumes its paused command queue.
        self.complete_with_event(EVENT_REG_DOMAIN_COMPLETE)

    def complete_with_event(self, vector, payload=b''):
        if not self.event_mask & vector:
            self.command_event = vector, payload

    def publish_event(self):
        if self.active_event_slot is not None or not self.events:
            return
        slot = self.next_event_slot
        vector, payload = self.events.popleft()
        addr = EVENT_MBOX + slot * EVENT_MBOX_SIZE
        mailbox = struct.pack('<I', vector) + payload
        self.mem_write(addr, mailbox.ljust(EVENT_MBOX_SIZE, b'\0'))
        self.active_event_slot = slot
        self.next_event_slot = 1 - slot
        log(f'event {"AB"[slot]}: {vector:#010x}')
        interrupt = (INTR_EVENT_A, INTR_EVENT_B)[slot]
        if vector == EVENT_SCAN_COMPLETE and payload[0]:
            interrupt |= INTR_DATA
        self.raise_intr(interrupt)

    def event_ack(self):
        slot = self.active_event_slot
        if slot is not None:
            self.wr32(EVENT_MBOX + slot * EVENT_MBOX_SIZE, 0)
            self.active_event_slot = None
            if self.trace:
                log(f'event {"AB"[slot]} acknowledged')
            self.publish_event()

    def fw_status(self, n):
        """The part of the firmware status block after the interrupt word (counters, RX descriptors)."""
        status = struct.pack('<B3x32I', self.rx_count, *self.rx_descriptors)
        return status.ljust(n, b'\0')[:n]

    def queue_beacon(self, access_point):
        now = time.monotonic_ns() // 1000
        frame = access_point.beacon(now, self.rx_count)
        length = RX_DESCRIPTOR.size + len(frame)
        descriptor = RX_DESCRIPTOR.pack(length, RX_SCAN_RESULT, 0, 14, CHANNEL, -42, 70,
                                        now & 0xffffffff, RX_CLASS_BEACON, 0, 0, 0)
        self.rx_fifo.extend(descriptor + frame + bytes(-length % RX_BLOCK_SIZE))
        self.rx_descriptors[self.rx_count % RX_SLOTS] = length << 8
        self.rx_count = (self.rx_count + 1) & 0xff

    def raise_intr(self, bits):
        self.pending |= bits
        self.update_irq()

    def update_irq(self):
        level = bool(self.pending & ~self.mask)
        if level != self.line:
            self.line = level
            self.irq(level)

    def read(self, fn, addr, n, incr):
        if fn == 0:                          # ELP control
            out = bytes([self.elp]).ljust(n, b'\0')[:n] if addr == ELP_CTRL else bytes(n)
        elif addr >= PART_REGS and addr < PART_REGS + 32:
            out = b''.join(struct.pack('<I', self.part[(addr - PART_REGS) // 4 + i]) for i in range((n + 3) // 4))[:n]
        else:
            a = self.translate(addr)
            if a == RX_FIFO:
                out = bytes(self.rx_fifo[:n]).ljust(n, b'\0')
                del self.rx_fifo[:n]
            elif a == INTR_CLEAR and n > 4:   # firmware status block: interrupt cause, then counters
                out = struct.pack('<I', self.reg_read(a)) + self.fw_status(n - 4)
            elif n == 4 and a >= REGS:
                v = self.reg_read(a)
                out = struct.pack('<I', v) if v is not None else self.mem_read(a, 4)
            elif incr:
                out = self.mem_read(a, n)
            else:
                out = self.mem_read(a, 4) * ((n + 3) // 4)
                out = out[:n]
            if self.trace and REGS <= a < CMD_MBOX and (a, out) != self.last_read:
                log(f'R {a:08x} {n:5d}: ' + (f'{struct.unpack("<I", out)[0]:#010x}' if n == 4 else out[:16].hex()))
            self.last_read = (a, out)
            if a == CMD_MBOX and n >= 4 and self.command_event is not None:
                self.events.append(self.command_event)
                self.command_event = None
                self.publish_event()
        return out

    def write(self, fn, addr, data, incr):
        if fn == 0:
            if addr == ELP_CTRL and data:
                awake = bool(data[0] & ELP_WAKE)
                was_awake = bool(self.elp & ELP_WLAN_READY)
                self.elp = ELP_WAKE | ELP_WLAN_READY if awake else 0
                if self.trace:
                    log(f'ELP <- {data[0]:02x}')
                if self.running and awake and not was_awake:
                    self.raise_intr(INTR_HW_AVAILABLE)
            return
        if addr >= PART_REGS and addr < PART_REGS + 32:
            for i in range(0, len(data) - 3, 4):
                self.part[(addr - PART_REGS) // 4 + i // 4] = struct.unpack_from('<I', data, i)[0]
            if self.trace and self.part != self.last_part:
                self.last_part = list(self.part)
                p = self.part
                log('partitions: ' + ', '.join(f'{p[2*k+1]:08x}+{p[2*k]:x}' for k in range(3)) + f', {p[6]:08x}')
            return
        a = self.translate(addr)
        if self.trace and REGS <= a < CMD_MBOX and len(data) == 4:
            log(f'W {a:08x} {len(data):5d}: {struct.unpack("<I", data)[0]:#010x}')
        if len(data) == 4 and a >= REGS and self.reg_write(a, struct.unpack('<I', data)[0]):
            return
        if incr:
            self.mem_write(a, data)
        else:
            self.mem_write(a, data[-4:])

    def irq(self, level):
        if self.sock:
            self.sock.sendall(HDR.pack(IRQ, 1 if level else 0, 0, 0, 0, 0))


def recvn(s, n):
    b = bytearray()
    while len(b) < n:
        r = s.recv(n - len(b))
        if not r:
            raise ConnectionError
        b += r
    return bytes(b)


def serve(path, chip_factory):
    if os.path.exists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(1)
    log('listening on', path)
    while True:
        c, _ = srv.accept()
        log('QEMU connected')
        chip = chip_factory()                # a new boot: the chip starts from power-on
        chip.sock = c
        try:
            while True:
                t, fn, flags, _, addr, n = HDR.unpack(recvn(c, HDR.size))
                if t == READ:
                    data = chip.read(fn, addr, n, flags & 1 or flags & 2)
                    c.sendall(HDR.pack(READ_OK, fn, 0, 0, addr, len(data)) + data)
                elif t == WRITE:
                    chip.write(fn, addr, recvn(c, n), flags & 1 or flags & 2)
                    c.sendall(HDR.pack(WRITE_OK, fn, 0, 0, addr, 0))
                elif t == RESET:              # SDIO CMD0: the driver power-cycled the chip
                    if chip.line:
                        chip.irq(False)
                    chip = chip_factory()
                    chip.sock = c
                    log('chip reset')
                    c.sendall(HDR.pack(RESET_OK, 0, 0, 0, 0, 0))
                else:
                    log('unknown message', t)
        except (ConnectionError, OSError) as e:
            log('QEMU disconnected', e)
            c.close()


T0 = time.time()
if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sock', default=str(OUT / 'wifi.sock'))
    ap.add_argument('--trace', action='store_true', help='log every register access')
    a = ap.parse_args()
    serve(a.sock, lambda: Chip(a.trace))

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
import argparse, json, os, select, socket, struct, time
from collections import deque
from pathlib import Path

from wifi_air import CCMP_HEADER, PROTECTED, Air, header_size, is_eapol
from wifi_ap import CHANNEL, HEADER, RATES, load_access_points, station_ethernet
from wifi_network import EthernetStream
import hostipc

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
EVENT_PEER_REMOVED = 1 << 15
EVENT_REMAIN_ON_CHANNEL = 1 << 18
EVENT_REG_DOMAIN_COMPLETE = 1 << 19        # WL18xx DFS channel configuration completed
# Version the firmware reports in its static data. It matches the firmware_ti18xx.bin of NU5T-14G381-AD.
FW_VERSION = b'Rev 8.9.0.0.79'
ACX_EVENT_MAILBOX_MASK = 0x11
ACX_MEM_MAP = 0x04
PACKET_RAM = 0xB02000
TX_BLOCKS = 128
TX_AIR_TIME = 0.003                      # seconds from taking a packet to reporting it as sent (Chip.report_sent)
RX_BLOCKS = 128

# SDIO function 2 host window: partition registers and the sleep (ELP) register
PART_REGS = 0x1FFC0                          # size0, start0, size1, start1, size2, start2, start3
ELP_CTRL = 0x1FFFC                           # written through function 0 by the TI driver
ELP_WAKE = 1 << 0
ELP_WLAN_READY = 1 << 1
DATA_FIFO = 0xC00018
RX_SLOTS = 32
RX_BLOCK_SIZE = 256
# At most 31 unread frames: the driver compares positions modulo 32, so a completely full ring looks empty to it and it never reads again.
RX_FULL = (RX_SLOTS - 1) * RX_BLOCK_SIZE
# More are dropped, on purpose: a queue that refilled the FIFO was 3-4 times faster, but within 3-10 MB the unit's driver passed
# an empty packet on, io-pkt crashed and SYNC rebooted the unit.
RX_CLASS_BEACON = 4                        # beacon or probe response
RX_CLASS_MANAGEMENT = 1
RX_CLASS_DATA = 2
RX_CLASS_EAPOL = 5
RX_SCAN_RESULT = 4 << 3                     # one-shot scan tag in the QNX RX status byte
RX_DECRYPTED = 0x60                         # RX flags: received encrypted with AES, decrypted by the chip
RX_DESCRIPTOR = struct.Struct('<HBBBBbBIBBBB')
TX_DESCRIPTOR = struct.Struct('<HBBIHHBBBB')
TX_RESULT_SLOTS = 33
TX_UNPADDED = 0x80
TX_HEADER_PADDED = 1 << 1                   # attribute: 2 bytes between the 802.11 header and the payload
ROLE_AP, ROLE_P2P_GO = 2, 5
TEMPLATE_BEACON, TEMPLATE_PROBE_RESPONSE = 13, 14
KEY_ADD, KEY_REMOVE = 1, 2
AC_FOR_TID = (2, 3, 3, 2, 1, 1, 0, 0)


class ApRole:
    """An access point of the unit's own (hostapd_ti18xx on tiw_sap0). hostapd does authentication, association and the
    WPA2 key exchange; the chip sends the beacons, answers probe requests and knows a link per station."""

    def __init__(self, mac):
        self.mac = mac
        self.started = False
        self.ssid = b''
        self.channel = CHANNEL
        self.interval = 0.1                  # seconds between beacons
        self.global_link = self.broadcast_link = None
        self.templates = {}
        self.next_beacon = 0


class Chip:
    """WL18xx as seen from the host bus. Host addresses are translated through the four partitions the driver
    programs at 0x1FFC0 into chip addresses; chip memory is sparse."""

    def __init__(self, trace, ethernet=None, air=None):
        self.trace = trace
        self.ethernet = ethernet
        self.air = air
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
        self.ap_roles = {}                   # role ID -> ApRole
        self.peers = {}                      # link ID -> (role ID, MAC) of a station of ours
        self.keys = set()                    # link IDs with a pairwise key
        self.access_points = {}
        self.ap = None
        self.station = None
        self.station_role = None
        self.link_id = 0
        self.associated = False
        self.sequence = 0
        self.rx_count = 0
        self.rx_descriptors = [0] * RX_SLOTS
        self.rx_fifo = bytearray()
        self.tx_fifo = bytearray()
        self.tx_offset = 0                   # bytes of the current group of packets already taken (transmit)
        self.tx_index = 0
        self.tx_results = bytearray(TX_RESULT_SLOTS)
        self.sent = deque()                  # packets on the air: when to report, result, blocks, access category, link
        self.released_blocks = 0
        self.released_packets = bytearray(4)
        self.released_links = bytearray(16)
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

    def cmd_1(self):
        acx = int.from_bytes(self.mem_read(CMD_MBOX + 4, 2), 'little')
        if acx == ACX_MEM_MAP:
            layout = bytearray(96)
            struct.pack_into('<II', layout, 48, PACKET_RAM,
                             PACKET_RAM + (TX_BLOCKS + RX_BLOCKS) * RX_BLOCK_SIZE)
            struct.pack_into('<II', layout, 72, TX_BLOCKS, RX_BLOCKS)
            self.mem_write(CMD_MBOX + 4, struct.pack('<HH', acx, len(layout)) + layout)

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
            self.access_points = {ap.bssid: ap for ap in access_points}
            for access_point in access_points:
                self.queue_beacon(access_point)
        self.complete_with_event(EVENT_SCAN_COMPLETE, bytes([len(access_points)]))

    def cmd_39(self):
        # The QNX driver allocates the ID before enabling its role.
        role_id, kind, *mac = self.mem_read(CMD_MBOX + 4, 8)
        self.roles.add(role_id)
        self.remove_ap_role(role_id)
        if kind in (ROLE_AP, ROLE_P2P_GO):
            self.ap_roles[role_id] = ApRole(bytes(mac))

    def cmd_40(self):
        role_id = self.mem_read(CMD_MBOX + 4, 1)[0]
        self.roles.discard(role_id)
        self.remove_ap_role(role_id)
        if self.station_role == role_id:
            self.clear_association()

    def cmd_32(self):
        role_id = self.mem_read(CMD_MBOX + 4, 1)[0]
        if role_id not in self.roles or role_id >= 16:
            return self.CMD_STATUS_INVALID_PARAM
        # QNX's event mailbox places the remain-on-channel role bitmap at byte 24.
        self.complete_with_event(EVENT_REMAIN_ON_CHANNEL, bytes(20) + struct.pack('<H', 1 << role_id))

    def cmd_41(self):
        body = self.mem_read(CMD_MBOX + 4, 56)
        role = self.ap_roles.get(body[0])
        if role:
            role.channel = body[2]
            role.global_link, role.broadcast_link = body[8], body[9]
            role.interval = max(int.from_bytes(body[10:12], 'little') or 100, 20) * 1024e-6
            role.ssid = body[23:23 + min(body[22], 32)]
            role.started = True
            log(f'access point of the unit started, channel {role.channel}')
            return
        ap = self.access_points.get(body[4:10])
        if ap and not ap.pmk:
            if ap != self.ap:
                self.clear_association()
            self.ap, self.station_role, self.link_id = ap, body[0], body[10]

    def cmd_42(self):
        role_id = self.mem_read(CMD_MBOX + 4, 1)[0]
        if self.station_role == role_id:
            self.clear_association()
        role = self.ap_roles.get(role_id)
        if role and role.started:
            role.started = False
            self.forget_peers(role_id)
            log('access point of the unit stopped')

    # --- the unit's own access point ---
    def remove_ap_role(self, role_id):
        self.ap_roles.pop(role_id, None)
        self.forget_peers(role_id)

    def forget_peers(self, role_id):
        for link_id in [n for n, peer in self.peers.items() if peer[0] == role_id]:
            del self.peers[link_id]
            self.keys.discard(link_id)

    def cmd_12(self):                        # frame templates: the beacon and probe response hostapd composed
        role_id, kind, length = struct.unpack('<BBH', self.mem_read(CMD_MBOX + 4, 4))
        if role_id in self.ap_roles and kind in (TEMPLATE_BEACON, TEMPLATE_PROBE_RESPONSE) and length <= 548:
            self.ap_roles[role_id].templates[kind] = self.mem_read(CMD_MBOX + 20, length)

    def cmd_37(self):                        # add peer: MAC (6), link ID, association ID, ..., role ID at byte 20
        body = self.mem_read(CMD_MBOX + 4, 21)
        if body[20] in self.ap_roles:
            self.peers[body[6]] = body[20], body[:6]
            self.keys.discard(body[6])
            log(f'station added to the access point of the unit, link {body[6]}')

    def cmd_38(self):                        # remove peer: the driver waits for the event
        link_id = self.mem_read(CMD_MBOX + 4, 1)[0]
        self.keys.discard(link_id)
        if self.peers.pop(link_id, None):
            log(f'station removed from the access point of the unit, link {link_id}')
        self.complete_with_event(EVENT_PEER_REMOVED, bytes(12) + struct.pack('<I', 1 << (link_id & 31)))

    def cmd_9(self):                         # keys: only whether a station's link has one
        link_id, _, _, _, action = struct.unpack('<BBBBH', self.mem_read(CMD_MBOX + 4, 6))
        if link_id in self.peers:
            if action == KEY_ADD:
                self.keys.add(link_id)
            elif action == KEY_REMOVE:
                self.keys.discard(link_id)

    def ap_role_of_link(self, link_id):
        if link_id in self.peers:
            return self.ap_roles.get(self.peers[link_id][0])
        return next((role for role in self.ap_roles.values()
                     if role.started and link_id in (role.global_link, role.broadcast_link)), None)

    def ap_transmit(self, role, frame, attributes):
        """hostapd's and the unit's frames to its stations. Nothing is encrypted on our "air": the space the driver left for
        the CCMP header goes, and the Protected bit with it."""
        control = int.from_bytes(frame[:2], 'little')
        size = header_size(control)
        end = len(frame) - (attributes >> 10 & 3)    # padding of the last word
        payload = size + (2 if attributes & TX_HEADER_PADDED else 0)
        if control & PROTECTED:
            payload += CCMP_HEADER
        frame = struct.pack('<H', control & ~PROTECTED) + frame[2:size] + frame[payload:end]
        if self.trace:
            log(f'access point TX {control:#06x}, size {len(frame)}')
        if self.air:
            self.air.send(role.channel, frame)
        return True

    def ap_template(self, role, kind, receiver=None):
        frame = role.templates.get(kind)
        if not frame or len(frame) < 36:
            return
        frame = bytearray(frame)
        if receiver:
            frame[4:10] = receiver
        struct.pack_into('<HQ', frame, 22, self.next_sequence() << 4, time.monotonic_ns() // 1000)
        self.air.send(role.channel, bytes(frame))

    def beacons(self):
        """Send the beacons that are due; returns the seconds until the next one, None without an access point."""
        now, wait = time.monotonic(), None
        for role in self.ap_roles.values():
            if role.started and self.air and self.air.clients:
                if now >= role.next_beacon:
                    self.ap_template(role, TEMPLATE_BEACON)
                    role.next_beacon = now + role.interval
                left = role.next_beacon - now
                wait = left if wait is None else min(wait, left)
        return wait

    def receive_air(self, channel, frame):
        """A frame of a station (wifi_station.py)."""
        if not self.running or len(frame) < HEADER.size:
            return
        control, _, receiver, sender, _, _ = HEADER.unpack_from(frame)
        kind, subtype = control & 0x0c, control & 0xfc
        for role_id, role in self.ap_roles.items():
            if not role.started or (channel and channel != role.channel):
                continue
            if subtype == 0x40:              # probe request, for any network or for this one
                name = frame[HEADER.size:]
                if (receiver in (role.mac, b'\xff' * 6) and len(name) >= 2 and name[0] == 0 and
                        name[2:2 + name[1]] in (b'', role.ssid)):
                    self.ap_template(role, TEMPLATE_PROBE_RESPONSE, sender)
                continue
            if receiver != role.mac or kind not in (0x00, 0x08) or (kind == 0x08 and control & 0x300 != 0x100):
                continue
            # A station without a link of its own goes to hostapd through the global one.
            link_id = next((n for n, peer in self.peers.items() if peer == (role_id, sender)), role.global_link)
            packet_class, flags = RX_CLASS_MANAGEMENT, 0
            if kind == 0x08:
                packet_class = RX_CLASS_DATA
                if is_eapol(frame):
                    packet_class = RX_CLASS_EAPOL
                elif link_id in self.keys:   # the driver sees that it came encrypted; header and check value are gone
                    frame = struct.pack('<H', control | PROTECTED) + frame[2:]
                    flags = RX_DECRYPTED
            if self.queue_receive(frame, packet_class, link_id, flags=flags, channel=role.channel):
                self.signal_receive()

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
        status = bytearray(236)
        struct.pack_into('<B3x32I', status, 4, self.rx_count, *self.rx_descriptors)
        struct.pack_into('<II', status, 0x94, self.released_blocks, TX_BLOCKS)
        status[0x9c:0xa0] = self.released_packets
        status[0xa0:0xb0] = self.released_links
        status[0xb8] = self.tx_index
        status[0xb9:0xda] = self.tx_results
        # TX thresholds the driver applies per link (AC, power save, suspended, slow/fast priority, slow/fast
        # stop). Left at zero, every link may queue zero packets and nothing is ever sent.
        status[0xe0:0xe7] = bytes((64, 3, 3, 10, 10, 32, 32))
        return bytes(status[4:]).ljust(n, b'\0')[:n]

    def next_sequence(self):
        sequence = self.sequence
        self.sequence = (sequence + 1) & 0xfff
        return sequence

    def queue_beacon(self, access_point):
        frame = access_point.beacon(time.monotonic_ns() // 1000, self.next_sequence())
        self.queue_receive(frame, RX_CLASS_BEACON, 0, RX_SCAN_RESULT)

    def queue_receive(self, frame, packet_class, link_id, status=0, flags=0, channel=CHANNEL):
        if len(self.rx_fifo) >= RX_FULL:
            return False
        now = time.monotonic_ns() // 1000
        length = RX_DESCRIPTOR.size + len(frame)
        descriptor = RX_DESCRIPTOR.pack(length, status, flags, 14, channel, -42, 70,
                                        now & 0xffffffff, packet_class, link_id, 0, 0)
        self.rx_fifo.extend(descriptor + frame + bytes(-length % RX_BLOCK_SIZE))
        self.rx_descriptors[self.rx_count % RX_SLOTS] = length << 8
        self.rx_count = (self.rx_count + 1) & 0xff
        return True

    def clear_association(self):
        self.ap = self.station = self.station_role = None
        self.associated = False

    def transmit(self, data):
        self.tx_fifo.extend(data)
        while len(self.tx_fifo) >= TX_DESCRIPTOR.size:
            length, blocks, control, _, _, attributes, packet_id, tid, link_id, _ = TX_DESCRIPTOR.unpack_from(self.tx_fifo)
            if not TX_DESCRIPTOR.size + HEADER.size <= length <= 4096:
                log(f'invalid TX descriptor length {length}, transfer {len(self.tx_fifo)}')
                self.tx_fifo.clear(); self.tx_offset = 0
                return
            # The driver sends packets in groups (one SDIO transfer): all but the last are marked unpadded and aligned to
            # 4 bytes, and the last is followed by padding that brings the whole group to a block boundary (as Linux's
            # wl18xx_pre_pkt_send). Up to v0.6 the padding was taken from the last packet alone: after a group the model
            # read packet data as a descriptor and reported packet IDs that did not exist as sent, and io-pkt crashed
            # on a null pointer in the driver's TX-complete handler (issue #5, found by ADFifteen).
            if control & TX_UNPADDED:
                end = length + (-length % 4)
            else:
                end = length + (-(self.tx_offset + length) % RX_BLOCK_SIZE)
            if len(self.tx_fifo) < end:
                return
            frame = bytes(self.tx_fifo[TX_DESCRIPTOR.size:length])
            del self.tx_fifo[:end]
            self.tx_offset = self.tx_offset + end if control & TX_UNPADDED else 0
            role = self.ap_role_of_link(link_id)
            success = self.ap_transmit(role, frame, attributes) if role else self.transmit_frame(frame, link_id)
            self.sent.append((time.monotonic() + TX_AIR_TIME, (packet_id & 0x7f) | (0 if success else 0x80), blocks,
                              AC_FOR_TID[tid & 7], link_id))

    def report_sent(self):
        """Report the packets whose time on the air is over; returns the seconds until the next one, or None.

        A real chip needs a while to send, and the driver relies on it: it hands a packet over and only then takes it
        off its own send queue. Reported at once, the other CPU freed the packet in between, its memory was used for a
        received one, and the driver cleared the link of that one while it waited in io-pkt's queue: the queue lost
        packets but not their count, io-pkt crashed on a null pointer in ip_input, and the unit restarted."""
        now, done = time.monotonic(), False
        while self.sent and self.sent[0][0] <= now:
            _, result, blocks, ac, link_id = self.sent.popleft()
            self.tx_results[self.tx_index] = result
            self.tx_index = (self.tx_index + 1) % TX_RESULT_SLOTS
            self.released_blocks = (self.released_blocks + blocks) & 0xffffffff
            self.released_packets[ac] = (self.released_packets[ac] + 1) & 0xff
            if link_id < len(self.released_links):
                self.released_links[link_id] = (self.released_links[link_id] + 1) & 0xff
            done = True
        if done:
            self.raise_intr(INTR_DATA)
        return max(0, self.sent[0][0] - now) if self.sent else None

    def transmit_frame(self, frame, link_id):
        control, _, receiver, sender, address3, _ = HEADER.unpack_from(frame)
        subtype = control & 0x00fc
        ap = self.access_points.get(receiver)
        if self.trace:
            log(f'TX subtype {subtype:#04x}, link {link_id}, size {len(frame)}')
        if not ap or ap.pmk:
            return False
        body = frame[HEADER.size:]
        if subtype == 0xb0 and len(body) >= 6 and body[:4] == b'\0\0\1\0':
            self.ap, self.station, self.link_id = ap, sender, link_id
            self.associated = False
            reply = ap.management_reply(0xb0, sender, self.next_sequence(), struct.pack('<HHH', 0, 2, 0))
        elif ap == self.ap and sender == self.station:
            if subtype in (0x00, 0x20):
                reply_body = struct.pack('<HHH', 1, 0, 0xc001) + RATES
                reply = ap.management_reply(subtype + 0x10, sender, self.next_sequence(), reply_body)
                self.associated = True
                self.link_id = link_id
                log('station associated to an open access point')
            elif subtype in (0xa0, 0xc0):
                self.clear_association()
                return True
            else:
                ethernet = station_ethernet(frame, control, sender, address3)
                if self.associated and ethernet and self.ethernet:
                    self.link_id = link_id
                    self.ethernet.send(ethernet.ljust(60, b'\0'))
                    return True
                return False
        else:
            return False
        return self.queue_receive(reply, RX_CLASS_MANAGEMENT, link_id)

    def receive_ethernet(self, ethernet):
        destination = ethernet[:6]
        if not self.associated or (destination != self.station and not destination[0] & 1):
            return
        if self.queue_receive(self.ap.downlink(ethernet, self.next_sequence()), RX_CLASS_DATA, self.link_id):
            self.signal_receive()

    def signal_receive(self):
        interrupt = INTR_DATA
        if not self.elp & ELP_WLAN_READY:
            self.elp = ELP_WAKE | ELP_WLAN_READY
            interrupt |= INTR_HW_AVAILABLE
        self.raise_intr(interrupt)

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
            if a == DATA_FIFO:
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
        if a == DATA_FIFO:
            self.transmit(data)
            return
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


CONTROL = OUT / 'wilink_ctl'


def control(chip):
    """Debugging aid: lines in out/wilink_ctl, read once and removed. 'event <vector> [payload hex]' publishes a
    firmware event, for example 'event 0x100 00' (scan complete, no results)."""
    try:
        lines = CONTROL.read_text().splitlines()
        CONTROL.unlink()
    except OSError:
        return
    for line in lines:
        word = line.split()
        if word == ['state']:                # is the receive side moving?
            log(f'state: receive FIFO {len(chip.rx_fifo)} bytes, count {chip.rx_count}, '
                f'pending {chip.pending:#x}, mask {chip.mask & 0xffffffff:#x}, line {chip.line}, sent {chip.released_packets.hex()}')
        if len(word) >= 2 and word[0] == 'event' and chip.running:
            chip.events.append((int(word[1], 0), bytes.fromhex(''.join(word[2:]))))
            chip.publish_event()
            log('control:', line)


def serve(name, net_name, air_name, trace):
    srv = hostipc.listen(name)
    air = Air(air_name)
    log('listening on', hostipc.env_addr(name))
    while True:
        c, _ = srv.accept()
        log('QEMU connected')
        ethernet = EthernetStream(net_name)
        chip = Chip(trace, ethernet, air)         # a new boot: the chip starts from power-on
        chip.sock = c
        try:
            while True:
                ethernet.connect()
                due = chip.beacons()
                wait = 1.0 if due is None else max(due, 0)
                uplink = ethernet.sock
                sent = chip.report_sent()
                if sent is not None:
                    wait = min(wait, sent)
                read_sockets = [c, *air.sockets()] + ([uplink] if uplink else [])
                write_sockets = [uplink] if uplink and ethernet.outgoing else []
                readable, writable, _ = select.select(read_sockets, write_sockets + air.waiting(), [], min(1.0, wait))
                if uplink in writable:
                    ethernet.flush()
                if uplink in readable and ethernet.sock:
                    for frame in ethernet.receive():
                        chip.receive_ethernet(frame)
                for channel, frame in air.poll(readable, writable):
                    chip.receive_air(channel, frame)
                control(chip)
                if c not in readable:
                    continue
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
                    chip = Chip(trace, ethernet, air)
                    chip.sock = c
                    log('chip reset')
                    c.sendall(HDR.pack(RESET_OK, 0, 0, 0, 0, 0))
                else:
                    log('unknown message', t)
        except (ConnectionError, OSError) as e:
            log('QEMU disconnected', e)
        finally:
            ethernet.close()
            c.close()


T0 = time.time()
if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--sock', default='wifi', help='endpoint name (hostipc)')
    ap.add_argument('--net-sock', default='wifi-net', help='endpoint name (hostipc)')
    ap.add_argument('--air-sock', default='wifi-air', help='endpoint name (hostipc)')
    ap.add_argument('--trace', action='store_true', help='log every register access')
    a = ap.parse_args()
    serve(a.sock, a.net_sock, a.air_sock, a.trace)

# SPDX-License-Identifier: GPL-2.0-or-later
"""The access point role of the Wi-Fi chip (wilink.py) and the simulated phone (wifi_station.py), with made-up data and a
stand-in for the unit's hostapd: no unit needed."""
import hashlib, hmac, os, struct, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import wifi_air, wifi_station, wilink
from wifi_ap import HEADER, LLC_SNAP, RATES

UNIT, PHONE = bytes.fromhex('025359000001'), bytes.fromhex('025359000002')
SSID, PASSWORD, ROLE, GLOBAL, BROADCAST, LINK = b'Test', 'made-up-1', 2, 4, 5, 6


class FakeAir:
    def __init__(self): self.clients, self.frames = [self], []
    def send(self, channel, frame): self.frames.append((channel, frame))


class FakeLink:
    outgoing = b''
    def __init__(self): self.frames = []
    def send(self, channel, frame): self.frames.append((channel, frame))


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        saved, saved_log = wilink.OUT, wilink.log
        wilink.OUT, wilink.log = Path(folder.name), lambda *a: None
        self.addCleanup(lambda: (setattr(wilink, 'OUT', saved), setattr(wilink, 'log', saved_log)))
        self.air = FakeAir()
        self.chip = wilink.Chip(False, None, self.air)
        self.chip.running, self.chip.event_mask = True, 0
        fixed = bytes(8) + struct.pack('<HH', 100, 0x11)
        body = fixed + bytes([0, len(SSID)]) + SSID + RATES + b'\x03\x01\x06' + wifi_station.RSN
        self.command(39, bytes([ROLE, 2]) + UNIT)
        for kind, subtype in ((13, 0x80), (14, 0x50)):
            frame = HEADER.pack(subtype, 0, b'\xff' * 6, UNIT, UNIT, 0) + body
            self.command(12, struct.pack('<BBH12x', ROLE, kind, len(frame)) + frame)
        self.command(41, bytes([ROLE, 0, 6]).ljust(8, b'\0') + bytes([GLOBAL, BROADCAST, 100, 0]).ljust(14, b'\0') +
                     bytes([len(SSID)]) + SSID)

    def command(self, number, body):
        self.chip.mem_write(wilink.CMD_MBOX, struct.pack('<HH', number, 0) + body)
        self.chip.command()
        self.assertEqual(self.chip.mem_read(wilink.CMD_MBOX + 2, 2), b'\1\0')

    def received(self):
        """(flags, class, link, frame) of what the driver would read."""
        out = []
        while self.chip.rx_fifo:
            fields = wilink.RX_DESCRIPTOR.unpack_from(self.chip.rx_fifo)
            out.append((fields[2], fields[8], fields[9], bytes(self.chip.rx_fifo[16:fields[0]])))
            del self.chip.rx_fifo[:fields[0] + -fields[0] % 256]
        return out

    def transmit(self, link, frame, attributes=0):
        length = 16 + len(frame)
        self.chip.transmit((wilink.TX_DESCRIPTOR.pack(length, 1, 0, 0, 0, attributes, 1, 0, link, 0) + frame)
                           .ljust(length + -length % 256, b'\0'))


class AccessPoint(Case):
    def test_answers_a_search(self):
        for name in (b'', SSID):
            self.chip.receive_air(0, HEADER.pack(0x40, 0, b'\xff' * 6, PHONE, b'\xff' * 6, 0) + bytes([0, len(name)]) + name)
            channel, frame = self.air.frames.pop()
            self.assertEqual((channel, frame[:1], frame[4:10], frame[10:16]), (6, b'\x50', PHONE, UNIT))
        for body in (b'\0\5Other', b'\0', b''):
            self.chip.receive_air(0, HEADER.pack(0x40, 0, b'\xff' * 6, PHONE, b'\xff' * 6, 0) + body)
        self.assertEqual((self.air.frames, self.received()), ([], []))

    def test_beacons_only_while_started_and_heard(self):
        self.assertLessEqual(self.chip.beacons(), 0.103)
        self.assertEqual(self.air.frames.pop()[1][:1], b'\x80')
        self.air.clients = []
        self.assertIsNone(self.chip.beacons())
        self.command(42, bytes([ROLE]))
        self.air.clients = [1]
        self.assertIsNone(self.chip.beacons())

    def test_links_and_protection(self):
        data = HEADER.pack(0x0108, 0, UNIT, PHONE, UNIT, 0) + LLC_SNAP + b'\x08\0abc'
        self.chip.receive_air(6, data)
        self.command(37, PHONE + bytes([LINK]) + bytes(13) + bytes([ROLE]))
        self.chip.receive_air(6, data)
        self.command(9, struct.pack('<BBBBH', LINK, 0, 0, 0, wilink.KEY_ADD))
        self.chip.receive_air(6, data)
        protected = data[:1] + b'\x41' + data[2:]
        self.assertEqual(self.received(), [(0, 2, GLOBAL, data), (0, 2, LINK, data), (0x60, 2, LINK, protected)])
        self.chip.receive_air(11, data)      # another channel
        self.assertEqual(self.received(), [])
        self.command(38, bytes([LINK]))
        self.assertEqual(self.chip.command_event, (wilink.EVENT_PEER_REMOVED, bytes(12) + struct.pack('<I', 1 << LINK)))
        self.chip.receive_air(6, data)
        self.assertEqual(self.received()[0][2], GLOBAL)

    def test_transmit_leaves_only_the_frame(self):
        self.command(37, PHONE + bytes([LINK]) + bytes(13) + bytes([ROLE]))
        payload = LLC_SNAP + b'\x08\0abc'
        plain = HEADER.pack(0x0208, 0, PHONE, UNIT, UNIT, 0)
        protected = HEADER.pack(0x4208, 0, PHONE, UNIT, UNIT, 0) + bytes(8)
        self.transmit(LINK, plain + payload)
        self.transmit(LINK, protected + payload + b'zz', 2 << 10)
        self.transmit(BROADCAST, protected + payload)
        qos = HEADER.pack(0x4288, 0, PHONE, UNIT, UNIT, 0) + b'\0\0'
        self.transmit(LINK, qos + b'pp' + bytes(8) + payload, wilink.TX_HEADER_PADDED)
        self.assertEqual([f for _, f in self.air.frames],
                         [plain + payload] * 3 + [HEADER.pack(0x0288, 0, PHONE, UNIT, UNIT, 0) + b'\0\0' + payload])
        self.assertEqual(self.chip.released_links[LINK], 0)          # reported later, when their time on the air is over
        self.assertGreater(self.chip.report_sent(), 0)
        self.chip.sent = type(self.chip.sent)((0, *packet[1:]) for packet in self.chip.sent)
        self.assertIsNone(self.chip.report_sent())
        self.assertEqual(self.chip.released_links[LINK], 3)


class Join(Case):
    def test_master_key(self):               # test vector of IEEE 802.11 (annex J.4)
        self.assertEqual(wifi_station.pmk('password', b'IEEE').hex(),
                         'f42c6fc52df0ebef9ebb4b90b38a5f902e83fe1b135a70e23aed762e9710a12e')

    def exchange(self, password):
        got, said, link = [], [], FakeLink()
        phone = wifi_station.Station('Test', password, PHONE, got.append, lambda *a: said.append(' '.join(a)), link)
        phone.tick()

        def pump():                          # both ways over the chip
            for channel, frame in link.frames: self.chip.receive_air(channel, frame)
            link.frames.clear()
            heard = self.received()
            for _, frame in self.air.frames: phone.frame(frame)
            self.air.frames.clear()
            return heard

        pump()                               # probe request and response; then authentication is on its way
        self.assertEqual(pump()[0][3][:1], b'\xb0')
        self.transmit(GLOBAL, HEADER.pack(0xb0, 0, PHONE, UNIT, UNIT, 0) + struct.pack('<HHH', 0, 2, 0))
        pump()
        request = pump()[0][3]
        self.assertIn(wifi_station.RSN, request)
        self.transmit(GLOBAL, HEADER.pack(0x10, 0, PHONE, UNIT, UNIT, 0) + struct.pack('<HHH', 0x11, 0, 0xc001))
        self.command(37, PHONE + bytes([LINK]) + bytes(13) + bytes([ROLE]))
        nonce, head = b'n' * 32, HEADER.pack(0x0208, 0, PHONE, UNIT, UNIT, 0) + LLC_SNAP + wifi_air.EAPOL
        first = wifi_station.KEY_FRAME.pack(2, 3, 95, 2, 0x8a, 16, 1, nonce, bytes(32), bytes(16), 0)
        self.transmit(LINK, head + first)
        pump()
        _, kind, on, frame = pump()[0]
        self.assertEqual((kind, on), (wilink.RX_CLASS_EAPOL, LINK))
        second = frame[32:]
        key = wifi_station.confirmation_key(wifi_station.pmk(PASSWORD, SSID), UNIT, PHONE, nonce, second[17:49])
        right = hmac.new(key, second[:81] + bytes(16) + second[97:], hashlib.sha1).digest()[:16] == second[81:97]
        self.transmit(LINK, head + wifi_station.key_frame(0x13ca, 2, nonce, b'wrapped-keys', key))
        pump(); pump()
        return phone, got, right

    def test_right_password(self):
        phone, got, right = self.exchange(PASSWORD)
        self.assertTrue(right)
        self.assertEqual(phone.state, 'up')
        phone.frame(HEADER.pack(0x0208, 0, PHONE, UNIT, UNIT, 0) + LLC_SNAP + b'\x08\0abc')
        self.assertEqual(got, [PHONE + UNIT + b'\x08\0abc'])

    def test_wrong_password(self):
        phone, _, right = self.exchange('something-else')
        self.assertFalse(right)
        self.assertEqual(phone.state, 'keys')


if __name__ == '__main__':
    unittest.main()

# SPDX-License-Identifier: GPL-2.0-or-later
"""How the Bluetooth chip (bluetooth.py) joins a phone's data packets for the unit, with made-up data: no adapter needed."""
import os, struct, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import bluetooth


def packet(handle, flags, data): return struct.pack('<BHH', bluetooth.DATA, handle | flags, len(data)) + data


def message(channel, data): return struct.pack('<HH', len(data), channel) + data


FIRST, MORE = bluetooth.FIRST, bluetooth.MORE
MUSIC = message(0x40, bytes(i & 255 for i in range(965)))
SHORT = message(1, b'abc')


class Join(unittest.TestCase):
    def setUp(self):
        self.j = bluetooth.Joiner()
        self.j.command(bluetooth.HOST_BUFFER_SIZE, bytes.fromhex('01330c070d10ff77010800'))          # 4109 bytes

    def feed(self, data, size):
        out = []
        for i in range(0, len(data), size): out += self.j.data(packet(1, MORE if i else FIRST, data[i:i + size]))
        return out

    def test_parts_become_one_packet(self):
        self.assertEqual(self.feed(MUSIC, 344), [packet(1, FIRST, MUSIC)])

    def test_a_whole_message_passes_at_once(self):
        self.assertEqual(self.j.data(packet(1, FIRST, SHORT)), [packet(1, FIRST, SHORT)])

    def test_connections_are_apart(self):
        self.assertEqual(self.j.data(packet(1, FIRST, MUSIC[:344])), [])
        self.assertEqual(self.j.data(packet(2, FIRST, SHORT)), [packet(2, FIRST, SHORT)])
        self.assertEqual(self.j.data(packet(1, MORE, MUSIC[344:])), [packet(1, FIRST, MUSIC)])

    def test_nothing_is_lost(self):
        self.j.data(packet(1, FIRST, MUSIC[:344]))                                                    # never completed
        self.assertEqual(self.j.data(packet(1, FIRST, SHORT)), [packet(1, FIRST, MUSIC[:344]), packet(1, FIRST, SHORT)])
        self.assertEqual(self.j.data(packet(1, MORE, b'x')), [packet(1, MORE, b'x')])                 # no first part

    def test_never_larger_than_the_unit_takes(self):
        big = message(9, bytes(6000)); out = self.feed(big, 1000)
        self.assertEqual(b''.join(p[5:] for p in out), big)
        self.assertLessEqual(max(len(p) - 5 for p in out), 4109)

    def test_as_is_without_a_size_or_with_flow_control(self):
        part = packet(1, FIRST, MUSIC[:344])
        self.j.command(bluetooth.HOST_FLOW_CONTROL, bytes.fromhex('01310c0101')); self.assertEqual(self.j.data(part), [part])
        self.j.command(bluetooth.RESET, bytes.fromhex('01030c00')); self.assertEqual(self.j.data(part), [part])


if __name__ == '__main__': unittest.main()

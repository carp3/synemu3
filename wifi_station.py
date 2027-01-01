#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""A simulated phone in the unit's own Wi-Fi network: joins it (open or WPA2-Personal), gets an address from the unit's
DHCP server, pings the unit and, if asked, connects to one of its TCP ports. A real phone: wifi_phone.py.

  python3 wifi_station.py SSID [--password P] [--address A] [--tcp PORT] [--hold SECONDS]

The network must be running in the unit (hostapd_ti18xx on tiw_sap0, for example started by a mod). SYNEMU_WIFI_PASSWORD
is used without --password. Exit code 0: everything worked."""
import argparse, hashlib, hmac, os, select, socket, struct, sys, time

import wifi_air
from wifi_ap import BROADCAST, CCMP, HEADER, LLC_SNAP, PSK

SUPPORTED_RATES = b'\x01\x08\x82\x84\x8b\x96\x0c\x12\x18\x24\x32\x04\x30\x48\x60\x6c'
RSN = struct.pack('<BBH4sH4sH4sH', 48, 20, 1, CCMP, 1, CCMP, 1, PSK, 0)
# Key information of an EAPOL-Key frame
KEY_PAIRWISE, KEY_ACK, KEY_MIC, KEY_SECURE, KEY_AES = 8, 0x80, 0x100, 0x200, 2
KEY_FRAME = struct.Struct('>BBHBHHQ32s32s16sH')  # up to the length of the key data; the MIC is at 81


def pmk(password, ssid):
    return hashlib.pbkdf2_hmac('sha1', password.encode(), ssid, 4096, 32)


def confirmation_key(master, ap, station, ap_nonce, nonce):
    """The first 16 bytes of the pairwise transient key. The others would encrypt, which nothing does on our air."""
    data = min(ap, station) + max(ap, station) + min(ap_nonce, nonce) + max(ap_nonce, nonce)
    return hmac.new(master, b'Pairwise key expansion\0' + data + b'\0', hashlib.sha1).digest()[:16]


def key_frame(info, replay, nonce, data, key):
    body = KEY_FRAME.pack(2, 3, KEY_FRAME.size - 4 + len(data), 2, info, 0, replay, nonce, bytes(32), bytes(16), len(data)) + data
    return body[:81] + hmac.new(key, body, hashlib.sha1).digest()[:16] + body[97:]


def elements(data):
    found = {}
    while len(data) >= 2 and len(data) >= 2 + data[1]:
        found.setdefault(data[0], data[2:2 + data[1]])
        data = data[2 + data[1]:]
    return found


class Station:
    """The radio side: joins the network and turns Ethernet frames into 802.11 frames and back. on_ethernet gets what the
    access point sends once the network is up."""

    def __init__(self, ssid, password, mac, on_ethernet, log=print, link=None):
        self.ssid, self.mac, self.on_ethernet, self.log = ssid.encode(), mac, on_ethernet, log
        self.master = pmk(password, self.ssid) if password else None
        self.link = link or wifi_air.connect()
        self.sequence = 0
        self.hint = None
        self.reset()

    def advise(self, text):
        if text != self.hint:                # once is enough
            self.log(text)
        self.hint = text

    def reset(self):
        self.state = 'searching'             # authenticating, associating, keys, up
        self.bssid, self.channel, self.key, self.retry = None, 0, None, 0

    def send(self, control, address1, address3, body):
        self.sequence = (self.sequence + 1) & 0xfff
        self.link.send(self.channel, HEADER.pack(control, 0, address1, self.mac, address3, self.sequence << 4) + body)

    def tick(self):
        """Ask (again) for the next step; call at least every second."""
        now = time.monotonic()
        if self.state == 'up' or now < self.retry:
            return
        if self.state == 'keys':             # the access point asks; when it has given up, start over
            self.reset()
        self.retry = now + 1
        if self.state == 'searching':
            self.send(0x40, BROADCAST, BROADCAST, bytes([0, len(self.ssid)]) + self.ssid + SUPPORTED_RATES)
        elif self.state == 'authenticating':
            self.send(0xb0, self.bssid, self.bssid, struct.pack('<HHH', 0, 1, 0))
        elif self.state == 'associating':
            capability = 0x0411 if self.master else 0x0401
            self.send(0x00, self.bssid, self.bssid, struct.pack('<HHBB', capability, 10, 0, len(self.ssid)) + self.ssid +
                      SUPPORTED_RATES + (RSN if self.master else b''))

    def leave(self):
        if self.bssid:
            self.send(0xc0, self.bssid, self.bssid, struct.pack('<H', 3))
        self.reset()

    def next_state(self, state, patience=0):
        self.state, self.retry = state, time.monotonic() + patience
        self.tick()

    def poll(self):
        """Handle what has arrived; ConnectionError when the emulator has gone."""
        for _, frame in self.link.receive():
            if len(frame) >= HEADER.size:
                self.frame(frame)

    def frame(self, frame):
        control, _, receiver, sender, address3, _ = HEADER.unpack_from(frame)
        body, subtype = frame[HEADER.size:], control & 0xfc
        if self.state == 'searching':
            if subtype in (0x80, 0x50) and len(body) >= 12:
                found = elements(body[12:])
                if found.get(0) != self.ssid:
                    return
                if bool(self.master) != (48 in found):
                    self.advise('the network ' + ('needs a password' if 48 in found else 'is open: leave the password out'))
                    self.retry = time.monotonic() + 5
                    return
                self.bssid, self.channel = sender, (found.get(3) or found.get(61) or b'\0')[0]
                self.log(f'found {self.ssid.decode()}, channel {self.channel}')
                self.next_state('authenticating')
            return
        if sender != self.bssid or (receiver != self.mac and not receiver[0] & 1):
            return
        if subtype == 0xb0 and self.state == 'authenticating' and len(body) >= 6:
            if body[4:6] == b'\0\0':
                self.next_state('associating')
        elif subtype == 0x10 and self.state == 'associating' and len(body) >= 6:
            if body[2:4] != b'\0\0':
                self.log(f'association refused, status {int.from_bytes(body[2:4], "little")}')
                return self.reset()
            self.log('associated')
            if self.master:
                self.next_state('keys', 15)
            else:
                self.next_state('up')
        elif subtype in (0xa0, 0xc0) and self.state != 'searching':
            if self.state == 'keys':
                self.advise('refused during the key exchange: is the password right?')
            else:
                self.log(f'sent away, reason {int.from_bytes(body[:2], "little")}')
            self.reset()
            self.retry = time.monotonic() + 2
        elif subtype in (0x08, 0x88) and control & 0x300 == 0x200:
            payload = frame[wifi_air.header_size(control):]
            if payload[:6] != LLC_SNAP or len(payload) < 8 or address3 == self.mac:
                return
            if payload[6:8] == wifi_air.EAPOL:
                self.eapol(payload[8:])
            elif self.state == 'up':
                self.on_ethernet(receiver + address3 + payload[6:])

    def eapol(self, frame):
        if not self.master or self.state not in ('keys', 'up', 'associating') or len(frame) < KEY_FRAME.size or frame[1] != 3:
            return
        _, _, length, _, info, _, replay, nonce, _, mic, _ = KEY_FRAME.unpack_from(frame)
        if not info & KEY_ACK:
            return
        if not info & KEY_MIC:               # message 1: the access point's nonce
            own = os.urandom(32)
            self.key = confirmation_key(self.master, self.bssid, self.mac, nonce, own)
            answer = key_frame(KEY_AES | KEY_PAIRWISE | KEY_MIC, replay, own, RSN, self.key)
        else:                                # message 3, or a new group key
            frame = frame[:4 + length]
            check = hmac.new(self.key or b'', frame[:81] + bytes(16) + frame[97:], hashlib.sha1).digest()[:16]
            if not self.key or not hmac.compare_digest(check, mic):
                return self.log('key message with a wrong check value')
            answer = key_frame(KEY_AES | info & KEY_PAIRWISE | KEY_MIC | KEY_SECURE, replay, bytes(32), b'', self.key)
        self.data(self.bssid, wifi_air.EAPOL + answer)
        if info & KEY_MIC and self.state != 'up':
            self.log('WPA2 keys agreed')
            self.next_state('up')

    def data(self, destination, payload):
        self.send(0x0108, self.bssid, destination, LLC_SNAP + payload)

    def send_ethernet(self, frame):
        """frame: Ethernet II, from this station's MAC."""
        if self.state == 'up':
            self.data(frame[:6], frame[12:])


# --- a small IP host on top, for the check on the command line ---
def checksum(data):
    data += b'\0' * (len(data) & 1)
    total = sum(struct.unpack(f'!{len(data) // 2}H', data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return ~total & 0xffff


def ip_packet(protocol, source, destination, payload):
    head = struct.pack('!BBHHHBBH4s4s', 0x45, 0, 20 + len(payload), 0, 0x4000, 64, protocol, 0, source, destination)
    return head[:10] + struct.pack('!H', checksum(head)) + head[12:] + payload


class Host:
    def __init__(self, args):
        self.mac = bytes(int(x, 16) for x in args.mac.split(':'))
        self.start = time.monotonic()
        self.station = Station(args.ssid, args.password, self.mac, self.ethernet, self.log)
        self.deadline = self.start + args.timeout
        self.transaction = os.urandom(4)
        self.address = socket.inet_aton(args.address) if args.address else None
        self.server = self.server_mac = self.offer = None
        self.pongs, self.port, self.tcp = set(), 0, None

    def log(self, *text):
        print('%7.2f' % (time.monotonic() - self.start), *text, flush=True)

    def send(self, destination, kind, payload):
        self.station.send_ethernet(destination + self.mac + struct.pack('!H', kind) + payload)

    def send_ip(self, protocol, payload):
        self.send(self.server_mac, 0x800, ip_packet(protocol, self.address, self.server, payload))

    def ethernet(self, frame):
        kind, data = int.from_bytes(frame[12:14], 'big'), frame[14:]
        if kind == 0x806 and len(data) >= 28:
            operation, sender_mac, sender, target = data[7], data[8:14], data[14:18], data[24:28]
            if sender == self.server:
                self.server_mac = sender_mac
            if operation == 1 and target == self.address:
                self.send(sender_mac, 0x806, struct.pack('!HHBBH', 1, 0x800, 6, 4, 2) + self.mac + self.address + sender_mac + sender)
        elif kind == 0x800 and len(data) >= 20:
            size, total, protocol, source = (data[0] & 15) * 4, int.from_bytes(data[2:4], 'big'), data[9], data[12:16]
            body = data[size:total]
            if protocol == 17 and body[2:4] == b'\0\x44' and body[12:16] == self.transaction:
                self.dhcp_answer(body[8:], source)
            elif protocol == 1 and source == self.server and body[:1] == b'\0' and len(body) >= 8:
                self.pongs.add(int.from_bytes(body[6:8], 'big'))
            elif protocol == 6 and source == self.server and len(body) >= 20 and int.from_bytes(body[2:4], 'big') == self.port:
                self.tcp = body[13]

    def dhcp(self, kind, options):
        body = struct.pack('!BBBB4sHH16x6s10x192x', 1, 1, 6, 0, self.transaction, 0, 0x8000, self.mac) + b'\x63\x82\x53\x63'
        body += bytes([53, 1, kind]) + options + b'\x37\x03\x01\x03\x06\xff'
        datagram = struct.pack('!HHHH', 68, 67, 8 + len(body), 0) + body
        self.send(BROADCAST, 0x800, ip_packet(17, bytes(4), b'\xff' * 4, datagram))

    def dhcp_answer(self, body, source):
        options, rest = {}, body[240:]
        while rest and rest[0] != 255:
            if rest[0] == 0:
                rest = rest[1:]
                continue
            if len(rest) < 2:
                break
            options[rest[0]] = rest[2:2 + rest[1]]
            rest = rest[2 + rest[1]:]
        kind = options.get(53, b'\0')[0]
        if kind == 2 and not self.offer:
            self.offer = b'\x32\x04' + body[16:20] + b'\x36\x04' + options.get(54, source)
        elif kind == 5 and self.offer:
            self.address, self.server = body[16:20], options.get(54, source)

    def until(self, what, done, action=lambda: None, wait=1.0):
        """Repeat action every `wait` seconds until done()."""
        again = 0
        while not done():
            now = time.monotonic()
            if now > self.deadline:
                self.log(f'FAILED: {what}')
                sys.exit(1)
            if now >= again and self.station.state == 'up':
                action()
                again = now + wait
            self.station.tick()
            waiting = [self.station.link] if self.station.link.outgoing else []
            readable, writable, _ = select.select([self.station.link], waiting, [], 0.1)
            if writable:
                self.station.link.flush()
            if readable:
                self.station.poll()

    def run(self, args):
        self.until('joining the network', lambda: self.station.state == 'up')
        if self.address:
            self.server = self.address[:3] + b'\x01'
        else:
            self.until('getting an address (DHCP)', lambda: self.address,
                       lambda: self.dhcp(3 if self.offer else 1, self.offer or b''), 3)
        self.log(f'address {socket.inet_ntoa(self.address)}, unit {socket.inet_ntoa(self.server)}')
        request = struct.pack('!HHBBH', 1, 0x800, 6, 4, 1) + self.mac + self.address + bytes(6) + self.server
        self.until('finding the unit (ARP)', lambda: self.server_mac, lambda: self.send(BROADCAST, 0x806, request))
        for n in range(1, args.ping + 1):
            echo = struct.pack('!BBHHH', 8, 0, 0, 0x5359, n) + bytes(48)
            echo = echo[:2] + struct.pack('!H', checksum(echo)) + echo[4:]
            sent = time.monotonic()
            self.until('ping', lambda: n in self.pongs, lambda: self.send_ip(1, echo), 2)
            self.log(f'ping {n}: {(time.monotonic() - sent) * 1000:.0f} ms')
        if args.tcp:
            self.port = 40000 + os.getpid() % 20000
            first = int.from_bytes(os.urandom(4), 'big')

            def segment(flags, sequence):
                head = struct.pack('!HHIIBBHHH', self.port, args.tcp, sequence & 0xffffffff, 0, 0x50, flags, 8192, 0, 0)
                pseudo = self.address + self.server + struct.pack('!HH', 6, len(head))
                self.send_ip(6, head[:16] + struct.pack('!H', checksum(pseudo + head)) + head[18:])
            self.until(f'TCP port {args.tcp}', lambda: self.tcp is not None, lambda: segment(2, first), 2)
            accepted = self.tcp & 0x12 == 0x12
            if accepted:
                segment(4, first + 1)
            self.log(f'TCP port {args.tcp}: ' + ('open' if accepted else 'refused'))
            if not accepted:
                self.station.leave()
                sys.exit(1)
        if args.hold:
            self.log(f'staying in the network for {args.hold:.0f} s')
            end = time.monotonic() + args.hold
            self.deadline = end + 1
            self.until('staying', lambda: time.monotonic() >= end)
        self.station.leave()
        self.log('OK')


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('ssid')
    p.add_argument('--password', default=os.environ.get('SYNEMU_WIFI_PASSWORD', ''))
    p.add_argument('--address', help='use this address instead of DHCP; the unit is then .1 of the same /24')
    p.add_argument('--mac', default='02:53:59:4e:00:01')
    p.add_argument('--ping', type=int, default=3)
    p.add_argument('--tcp', type=int, default=0, metavar='PORT')
    p.add_argument('--hold', type=float, default=0, metavar='SECONDS')
    p.add_argument('--timeout', type=float, default=90)
    args = p.parse_args()
    try:
        Host(args).run(args)
    except OSError as e:
        sys.exit(f'no connection to the emulator\'s Wi-Fi ({e}). Is the unit running, with Wi-Fi on?')


if __name__ == '__main__':
    main()

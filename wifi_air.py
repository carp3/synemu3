# SPDX-License-Identifier: GPL-2.0-or-later
"""The "air" between the unit's own access point (wilink.py) and the stations outside it (wifi_station.py).

wilink.py listens on the endpoint wifi-air. A record is u32 length (of what follows), u8 IEEE channel (0 = any), then an
802.11 frame without its check sequence. Nothing is encrypted there: frames have neither the Protected bit nor a CCMP
header. The WPA2 key exchange is real, so a station still needs the passphrase."""
import socket, struct

import hostipc
from wifi_ap import HEADER, LLC_SNAP

RECORD = struct.Struct('<IB')
MAX_FRAME = 2400
MAX_QUEUE = 512 * 1024                       # a station that does not read loses frames, as it would by radio
MAX_CLIENTS = 8
PROTECTED = 0x4000
CCMP_HEADER = 8
EAPOL = b'\x88\x8e'


def header_size(control):
    """Size of a data or management frame's header."""
    if control & 0x0c != 0x08:
        return HEADER.size
    return HEADER.size + (6 if control & 0x300 == 0x300 else 0) + (2 if control & 0x80 else 0)


def is_eapol(frame):
    size = header_size(int.from_bytes(frame[:2], 'little'))
    return frame[size:size + 8] == LLC_SNAP + EAPOL


class Link:
    """One end of a connection. Never blocks once connected."""

    def __init__(self, sock):
        self.sock = sock
        sock.setblocking(False)
        self.received = bytearray()
        self.outgoing = bytearray()

    def fileno(self):
        return self.sock.fileno()

    def close(self):
        self.sock.close()

    def send(self, channel, frame):
        if len(self.outgoing) < MAX_QUEUE:
            self.outgoing += RECORD.pack(1 + len(frame), channel) + frame
        self.flush()

    def flush(self):
        try:
            while self.outgoing:
                del self.outgoing[:self.sock.send(self.outgoing)]
        except BlockingIOError:
            pass
        except OSError:                      # the other end is gone: the next read says so
            self.outgoing.clear()

    def receive(self):
        """The records that have arrived; ConnectionError at the end of the connection."""
        try:
            data = self.sock.recv(65536)
        except BlockingIOError:
            return []
        if not data:
            raise ConnectionError('closed')
        self.received += data
        records = []
        while len(self.received) >= RECORD.size:
            length, channel = RECORD.unpack_from(self.received)
            if not 1 <= length <= 1 + MAX_FRAME:
                raise ConnectionError('bad record')
            if len(self.received) < 4 + length:
                break
            records.append((channel, bytes(self.received[RECORD.size:4 + length])))
            del self.received[:4 + length]
        return records


class Air:
    """The access point's end: every station hears every frame."""

    def __init__(self, name):
        self.server = hostipc.listen(name)
        self.server.setblocking(False)
        self.clients = []

    def sockets(self):
        return [self.server, *self.clients]

    def waiting(self):
        return [c for c in self.clients if c.outgoing]

    def send(self, channel, frame):
        for client in self.clients:
            client.send(channel, frame)

    def poll(self, readable, writable):
        """Serve the sockets select() reported; returns the frames that came in."""
        frames = []
        for client in list(self.clients):
            if client in writable:
                client.flush()
            if client in readable:
                try:
                    frames += client.receive()
                except OSError:
                    client.close()
                    self.clients.remove(client)
        if self.server in readable:
            try:
                sock, _ = self.server.accept()
            except OSError:
                return frames
            if len(self.clients) < MAX_CLIENTS:
                self.clients.append(Link(sock))
            else:
                sock.close()
        return frames


def connect(name='wifi-air'):
    return Link(hostipc.connect(name, 5))

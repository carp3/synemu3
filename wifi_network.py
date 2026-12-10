# SPDX-License-Identifier: GPL-2.0-or-later
"""The local Ethernet stream between the WiLink model and QEMU user networking."""

import socket
import struct
import time

LENGTH = struct.Struct('!I')
MAX_FRAME = 1518
MAX_QUEUE = 64 * 1024


class EthernetStream:
    def __init__(self, path):
        self.path = str(path)
        self.sock = None
        self.received = bytearray()
        self.outgoing = bytearray()
        self.next_attempt = 0

    def connect(self):
        if self.sock or time.monotonic() < self.next_attempt:
            return
        self.next_attempt = time.monotonic() + 1
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            connection.settimeout(0.1)
            connection.connect(self.path)
            connection.setblocking(False)
        except OSError:
            connection.close()
            return
        self.sock = connection

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None
        self.received.clear()
        self.outgoing.clear()

    def send(self, frame):
        if self.sock and 14 <= len(frame) <= MAX_FRAME and len(self.outgoing) < MAX_QUEUE:
            self.outgoing.extend(LENGTH.pack(len(frame)) + frame)

    def flush(self):
        try:
            n = self.sock.send(self.outgoing)
            del self.outgoing[:n]
        except BlockingIOError:
            pass
        except OSError:
            self.close()

    def receive(self):
        try:
            data = self.sock.recv(MAX_QUEUE)
        except BlockingIOError:
            return
        except OSError:
            data = b''
        if not data:
            self.close()
            return
        self.received.extend(data)
        while len(self.received) >= LENGTH.size:
            n, = LENGTH.unpack_from(self.received)
            if not 14 <= n <= MAX_FRAME:
                self.close()
                return
            end = LENGTH.size + n
            if len(self.received) < end:
                return
            frame = bytes(self.received[LENGTH.size:end])
            del self.received[:end]
            yield frame

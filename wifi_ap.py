#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Configuration and beacon frames for the emulator's virtual access points."""

import hashlib
import json
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path

AP_FILE = Path(__file__).resolve().parent / 'out' / 'wifi-aps.json'
MAX_ACCESS_POINTS = 16
CHANNEL = 1
BROADCAST = b'\xff' * 6
CCMP = b'\x00\x0f\xac\x04'
PSK = b'\x00\x0f\xac\x02'


@dataclass(frozen=True)
class AccessPoint:
    ssid: str
    pmk: str = ''

    @classmethod
    def create(cls, ssid, password):
        if not isinstance(ssid, str) or not ssid.strip() or '\0' in ssid:
            raise ValueError('Enter an SSID between 1 and 32 UTF-8 bytes.')
        try:
            name = ssid.encode('utf-8')
        except UnicodeError as exc:
            raise ValueError('Enter a valid UTF-8 SSID.') from exc
        if len(name) > 32:
            raise ValueError('Enter an SSID between 1 and 32 UTF-8 bytes.')
        if not isinstance(password, str) or (password and
                (not 8 <= len(password) <= 63 or any(not ' ' <= c <= '~' for c in password))):
            raise ValueError('Use 8 to 63 printable ASCII characters for the WPA2 passphrase.')
        pmk = hashlib.pbkdf2_hmac('sha1', password.encode('ascii'), name, 4096, 32).hex() if password else ''
        return cls(ssid, pmk)

    @property
    def bssid(self):
        return b'\x02' + hashlib.sha256(self.ssid.encode('utf-8')).digest()[:5]

    def beacon(self, timestamp, sequence):
        header = struct.pack('<HH6s6s6sH', 0x80, 0, BROADCAST, self.bssid, self.bssid, sequence << 4)
        capability = 1 | (0x10 if self.pmk else 0)  # ESS and, for WPA2, privacy
        fixed = struct.pack('<QHH', timestamp, 100, capability)
        ssid = self.ssid.encode('utf-8')
        rates = b'\x01\x04\x82\x84\x8b\x96'
        ds_parameters = bytes([3, 1, CHANNEL])
        rsn = b''
        if self.pmk:
            # RSN version 1, one CCMP pairwise cipher, one PSK AKM, no optional capabilities.
            suites = struct.pack('<H4sH4sH4sH', 1, CCMP, 1, CCMP, 1, PSK, 0)
            rsn = bytes([48, len(suites)]) + suites
        return header + fixed + bytes([0, len(ssid)]) + ssid + rates + ds_parameters + rsn


def load_access_points(path=AP_FILE):
    try:
        items = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    return [AccessPoint(item['ssid'], item.get('pmk', '')) for item in items[:MAX_ACCESS_POINTS]]


def save_access_points(access_points, path=AP_FILE):
    if len(access_points) > MAX_ACCESS_POINTS:
        raise ValueError(f'Configure up to {MAX_ACCESS_POINTS} access points.')
    path.parent.mkdir(parents=True, exist_ok=True)
    data = [{'ssid': ap.ssid, 'pmk': ap.pmk} for ap in access_points]
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write('\n')
            file.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

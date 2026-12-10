#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Configuration and beacon frames for the emulator's virtual access points."""

import hashlib
import json
import os
import struct
import tempfile

import hostipc
from dataclasses import dataclass
from pathlib import Path

AP_FILE = Path(__file__).resolve().parent / 'out' / 'wifi-aps.json'
MAX_ACCESS_POINTS = 16
CHANNEL = 1
BROADCAST = b'\xff' * 6
CCMP = b'\x00\x0f\xac\x04'
PSK = b'\x00\x0f\xac\x02'
RATES = b'\x01\x04\x82\x84\x8b\x96'
HEADER = struct.Struct('<HH6s6s6sH')
LLC_SNAP = b'\xaa\xaa\x03\x00\x00\x00'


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
        header = HEADER.pack(0x80, 0, BROADCAST, self.bssid, self.bssid, sequence << 4)
        capability = 1 | (0x10 if self.pmk else 0)  # ESS and, for WPA2, privacy
        fixed = struct.pack('<QHH', timestamp, 100, capability)
        ssid = self.ssid.encode('utf-8')
        ds_parameters = bytes([3, 1, CHANNEL])
        rsn = b''
        if self.pmk:
            # RSN version 1, one CCMP pairwise cipher, one PSK AKM, no optional capabilities.
            suites = struct.pack('<H4sH4sH4sH', 1, CCMP, 1, CCMP, 1, PSK, 0)
            rsn = bytes([48, len(suites)]) + suites
        return header + fixed + bytes([0, len(ssid)]) + ssid + RATES + ds_parameters + rsn

    def management_reply(self, subtype, station, sequence, body):
        return HEADER.pack(subtype, 0, station, self.bssid, self.bssid, sequence << 4) + body

    def downlink(self, ethernet, sequence):
        destination, source = ethernet[:6], ethernet[6:12]
        header = HEADER.pack(0x0208, 0, destination, self.bssid, source, sequence << 4)
        return header + LLC_SNAP + ethernet[12:]


def station_ethernet(frame, control, station, destination):
    """Convert a plain 802.11 frame sent to the AP into Ethernet II."""
    if control & 0x430F != 0x0108:
        return None
    qos = bool(control & 0x80)
    offset = HEADER.size + (2 if qos else 0)
    if qos and control & 0x8000:
        offset += 4
    payload = frame[offset:]
    if len(payload) < 8 or not payload.startswith(LLC_SNAP):
        return None
    return destination + station + payload[6:]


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
            hostipc.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

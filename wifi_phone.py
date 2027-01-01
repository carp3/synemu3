#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Lets a real phone into the unit's own Wi-Fi network, through a Wi-Fi adapter of this computer. Linux only, as root.

  sudo python3 wifi_phone.py SSID --password P --adapter wlan0

The network must be running in the unit. This makes the adapter an access point with the same name, password and BSSID
(needs iw and hostapd, and the adapter must not be connected to another network). For each phone that joins it, a station
with the phone's MAC joins the unit's network, and Ethernet frames pass between the two. The computer itself has no
address there: the phone gets its own from the unit.

--interface NAME uses an interface that is there already instead (an access point of your own, or a veth pair to test)."""
import argparse, ctypes, fcntl, os, select, shutil, signal, socket, struct, subprocess, sys, tempfile, time

import wifi_air
from wifi_station import Station

AP_INTERFACE = 'synemu-ap'
MAX_PHONES = wifi_air.MAX_CLIENTS - 1
IDLE = 300                                   # seconds without a frame after which a phone counts as gone
MAX_ETHERNET = 1514
EARLY = 16                                   # frames kept while the phone's station joins the unit's network
SIOCETHTOOL, ETHTOOL_SGRO, PACKET_OUTGOING, ETH_P_ALL = 0x8946, 0x2c, 4, 3


def log(*text):
    print('[wifi-phone]', *text, flush=True)


def short(mac):
    return '..:' + ':'.join('%02x' % b for b in mac[4:])     # logs get shared: not the whole address


class Phone:
    def __init__(self, bridge, mac):
        self.bridge, self.mac, self.seen, self.early = bridge, mac, time.monotonic(), []
        self.station = Station(bridge.ssid, bridge.password, mac, self.from_unit, lambda *a: log(short(mac), *a))

    def from_unit(self, frame):
        # Every station hears the broadcasts: pass them on once.
        if frame[0] & 1 and self is not next(p for p in self.bridge.phones.values() if p.station.state == 'up'):
            return
        self.bridge.send(frame)

    def to_unit(self, frame):
        self.seen = time.monotonic()
        if self.station.state == 'up':
            self.station.send_ethernet(frame)
        elif len(self.early) < EARLY:
            self.early.append(frame)

    def step(self, readable, writable):
        if self.station.link in writable:
            self.station.link.flush()
        if self.station.link in readable:
            self.station.poll()
        self.station.tick()
        if self.early and self.station.state == 'up':
            early, self.early = self.early, []
            for frame in early:
                self.station.send_ethernet(frame)


class Bridge:
    def __init__(self, ssid, password, interface, unit):
        self.ssid, self.password, self.unit, self.phones = ssid, password, unit, {}
        self.socket = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
        self.no_merging(interface)
        self.socket.bind((interface, ETH_P_ALL))
        self.socket.setblocking(False)

    def no_merging(self, interface):
        """Linux joins received TCP segments to frames larger than the unit's network can carry (GRO): switch it off."""
        value = ctypes.create_string_buffer(struct.pack('II', ETHTOOL_SGRO, 0), 8)
        request = struct.pack('16sP16x', interface.encode(), ctypes.addressof(value))
        try:
            fcntl.ioctl(self.socket, SIOCETHTOOL, request)
        except OSError as e:
            log(f'GRO stays on ({e.strerror}): large transfers may be slow')

    def send(self, frame):
        try:
            self.socket.send(frame)
        except OSError:                      # queue full or interface down: lost, as by radio
            pass

    def from_phones(self):
        for _ in range(64):
            try:
                frame, (_, _, direction, _, _) = self.socket.recvfrom(65536)
            except BlockingIOError:
                return
            sender = frame[6:12]
            if direction == PACKET_OUTGOING or len(frame) < 14 or sender[0] & 1 or sender == self.unit:
                continue
            if len(frame) > MAX_ETHERNET or frame[12:14] < b'\x06\x00' or frame[12:14] == wifi_air.EAPOL:
                continue                     # merged segments; not Ethernet II; keys of the real access point
            phone = self.phones.get(sender)
            if not phone:
                if len(self.phones) >= MAX_PHONES:
                    continue
                log('phone', short(sender))
                phone = self.phones[sender] = Phone(self, sender)
            phone.to_unit(frame)

    def run(self, alive):
        while alive():
            links = {p.station.link for p in self.phones.values()}
            readable, writable, _ = select.select([self.socket, *links], [n for n in links if n.outgoing], [], 0.5)
            if self.socket in readable:
                self.from_phones()
            for mac, phone in list(self.phones.items()):
                phone.step(readable, writable)
                if time.monotonic() - phone.seen > IDLE:
                    log('phone', short(mac), 'has gone')
                    self.drop(mac)

    def drop(self, mac):
        phone = self.phones.pop(mac)
        phone.station.leave()
        phone.station.link.close()


def find(ssid, password, timeout=30):
    """BSSID and channel of the unit's network."""
    station = Station(ssid, password, b'\x02' + os.urandom(5), lambda frame: None, log)
    end = time.monotonic() + timeout
    while not station.bssid:
        if time.monotonic() > end:
            sys.exit(f'the unit has no network called {ssid}')
        station.tick()
        if select.select([station.link], [], [], 0.2)[0]:
            station.poll()
    found = station.bssid, station.channel
    station.leave()
    station.link.close()
    return found


def run(*command, check=True):
    done = subprocess.run(command, capture_output=True, text=True)
    if check and done.returncode:
        sys.exit(f'{" ".join(command[:4])}: {(done.stderr or done.stdout).strip()}')


class AccessPoint:
    """hostapd on an interface of its own, next to the adapter's normal one."""

    def __init__(self, args, bssid, channel):
        for tool in ('iw', 'hostapd', 'ip'):
            if not shutil.which(tool):
                sys.exit(f'{tool} is missing: install it first')
        self.folder = tempfile.TemporaryDirectory(prefix='synemu-ap-')
        run('iw', 'dev', AP_INTERFACE, 'del', check=False)
        address = ':'.join('%02x' % b for b in bssid)
        run('iw', 'dev', args.adapter, 'interface', 'add', AP_INTERFACE, 'type', '__ap', 'addr', address)
        self.process = None
        try:
            if shutil.which('nmcli'):
                run('nmcli', 'device', 'set', AP_INTERFACE, 'managed', 'no', check=False)
            config = os.path.join(self.folder.name, 'hostapd.conf')
            lines = [f'interface={AP_INTERFACE}', 'driver=nl80211', 'ssid2=' + args.ssid.encode().hex(),
                     'hw_mode=' + ('g' if channel <= 14 else 'a'), f'channel={channel}', 'ieee80211n=1', 'wmm_enabled=1']
            if args.country:
                lines.append('country_code=' + args.country)
            if args.password:
                lines += ['wpa=2', 'wpa_passphrase=' + args.password, 'wpa_key_mgmt=WPA-PSK', 'rsn_pairwise=CCMP']
            with open(os.open(config, os.O_WRONLY | os.O_CREAT, 0o600), 'w') as file:
                file.write('\n'.join(lines) + '\n')
            self.process = subprocess.Popen(['hostapd', config], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            said = []
            for line in self.process.stdout:
                said.append(line.strip())
                if 'AP-ENABLED' in line:
                    break
            else:
                sys.exit('hostapd did not start:\n  ' + '\n  '.join(said[-6:]) +
                         f'\nIs {args.adapter} still connected to another network? Disconnect it first.')
            os.set_blocking(self.process.stdout.fileno(), False)
            # No address of the computer's on this network.
            run('sysctl', '-qw', f'net.ipv6.conf.{AP_INTERFACE}.disable_ipv6=1', check=False)
        except BaseException:
            self.close()
            raise

    def alive(self):
        try:
            os.read(self.process.stdout.fileno(), 65536)     # keep the pipe empty
        except BlockingIOError:              # nothing said
            pass
        return self.process.poll() is None

    def close(self):
        if self.process:
            self.process.terminate()
            self.process.wait()
        run('iw', 'dev', AP_INTERFACE, 'del', check=False)
        self.folder.cleanup()


def main():
    p = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    p.add_argument('ssid')
    p.add_argument('--password', default=os.environ.get('SYNEMU_WIFI_PASSWORD', ''))
    which = p.add_mutually_exclusive_group(required=True)
    which.add_argument('--adapter', help='Wi-Fi adapter to use, for example wlan0')
    which.add_argument('--interface', help='existing interface to use')
    p.add_argument('--country', help='country code for the radio rules, for example DE')
    args = p.parse_args()
    if not sys.platform.startswith('linux') or os.geteuid():
        sys.exit('Linux only, as root')
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))
    access_point = bridge = None
    try:
        bssid, channel = find(args.ssid, args.password)
        if args.adapter:
            access_point = AccessPoint(args, bssid, channel)
        bridge = Bridge(args.ssid, args.password, args.interface or AP_INTERFACE, bssid)
        log(f'ready: join {args.ssid} with the phone')
        bridge.run(access_point.alive if access_point else lambda: True)
        log('hostapd ended')
    except KeyboardInterrupt:
        pass
    except OSError as e:
        sys.exit(f'stopped: {e}. Is the unit running, with Wi-Fi on?')
    finally:
        for mac in list(bridge.phones) if bridge else []:
            bridge.drop(mac)
        if access_point:
            access_point.close()


if __name__ == '__main__':
    main()

#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Connect the running unit to an open virtual access point and get an address: wifi_connect.py [SSID]

The access point must be configured on the web interface's Wi-Fi page (without a passphrase). This drives the
unit's own supplicant (wpa_cli) and DHCP client through the root shell (sh.py), then checks a name lookup.
QEMU's user network gives the unit 10.0.2.15, gateway 10.0.2.2 and DNS 10.0.2.3; ICMP to the internet is not
forwarded, so check with TCP (for example a browser-like request from an app) rather than ping."""
import json, os, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = 'export PATH=$PATH:/fs/mp/bin:/fs/mp/usr/bin:/fs/mp/sbin:/fs/mp/usr/sbin'
W = 'wpa_cli_ti18xx -p /var/run/wpa_supplicant -i tiw_sta0'


def sh(*cmds, timeout=60):
    r = subprocess.run([sys.executable, os.path.join(HERE, 'sh.py'), PATH, *cmds], capture_output=True, text=True,
                       timeout=timeout + 30, env=dict(os.environ, SH_TIMEOUT=str(timeout)))
    return '\n'.join(line for line in r.stdout.splitlines()
                     if line.strip() and not line.startswith('#') and '__END' not in line)


def main():
    ssid = sys.argv[1] if len(sys.argv) > 1 else None
    if not ssid:
        try:
            aps = json.load(open(os.path.join(HERE, 'out', 'wifi-aps.json')))
            ssid = next(ap['ssid'] for ap in aps if not ap.get('pmk'))
        except (OSError, ValueError, StopIteration):
            sys.exit('no SSID given and no open access point on the Wi-Fi page')
    if '"' in ssid or "'" in ssid:
        sys.exit('quotes in the SSID are not supported')

    print(f'scanning for {ssid} ...', flush=True)
    for attempt in range(3):
        out = sh(f'{W} scan > /dev/null; sleep 6; {W} scan_results')
        if ssid in out.split():
            break
    else:
        sys.exit(f'{ssid} not found in the scan. If the supplicant stays in SCANNING, the Wi-Fi driver restarted '
                 f'during boot; restart the unit (./stop.sh, ./start.sh).')

    print('associating ...', flush=True)
    sh(f'for n in $({W} list_networks | tail -n +2 | cut -f1); do {W} remove_network $n > /dev/null; done',
       f'N=$({W} add_network | tail -1); {W} set_network $N ssid \'"{ssid}"\' > /dev/null; '
       f'{W} set_network $N key_mgmt NONE > /dev/null; {W} select_network $N > /dev/null')
    for _ in range(20):
        if 'wpa_state=COMPLETED' in sh(f'{W} status'):
            break
        time.sleep(1)
    else:
        sys.exit('association did not complete')

    print('requesting an address (DHCP) ...', flush=True)
    sh('slay -f dhcp.client 2>/dev/null; (dhcp.client -i tiw_sta0 -m -u -t 5 > /dev/null 2>&1 &)')
    for _ in range(20):
        out = sh('ifconfig tiw_sta0 | grep "inet "')
        if 'inet ' in out and 'inet 0.0.0.0' not in out:
            break
        time.sleep(1)
    else:
        sys.exit('no DHCP answer')
    print('connected:', out.split()[1], '| resolver:', sh('getconf _CS_RESOLVE').replace('_', ' '))


if __name__ == '__main__':
    main()

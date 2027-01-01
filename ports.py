# SPDX-License-Identifier: GPL-2.0-or-later
"""ports.py: port forwarding from this computer into the unit, with QEMU's own network (-netdev user, hostfwd).

The list is kept in out/ports.json. run.py starts QEMU with the entries whose port is free; the web server (/api/ports) adds and
removes them while the unit runs. Only programs on this computer can connect (127.0.0.1): programs in the unit may have no password.
The connection reaches the unit over its Wi-Fi."""
import errno, json, os, re, socket, sys

import hostipc

FILE = os.path.join(hostipc.OUT, 'ports.json')
UNIT = '10.0.2.15'                     # the address QEMU's network gives the unit, its first and only client
KNOWN = {21: 'FTP', 22: 'SSH', 23: 'Telnet', 80: 'web server', 443: 'web server (https)', 7000: 'phone projection, part of SYNC',
         8000: 'qconn (QNX development)', 8080: 'web server'}
MAX = 32


def load():
    try:
        with open(FILE) as f: data = json.load(f)
    except (OSError, ValueError): return []
    out = []
    for r in data if isinstance(data, list) else []:
        try: r = entry(r)
        except ValueError: continue
        if not any(same(r, o) for o in out): out.append(r)
    return out[:MAX]


def save(rules):
    os.makedirs(hostipc.OUT, exist_ok=True)
    with open(FILE + '.new', 'w') as f: json.dump(rules, f, indent=1)
    hostipc.replace(FILE + '.new', FILE)


def entry(r):
    """a checked copy of one entry"""
    if not isinstance(r, dict) or r.get('proto', 'tcp') not in ('tcp', 'udp'): raise ValueError('Choose TCP or UDP.')
    for k, where in (('host', 'this computer'), ('unit', 'SYNC 3')):
        if type(r.get(k)) is not int or not 1 <= r[k] <= 65535: raise ValueError(f'Enter a port from 1 to 65535 for {where}.')
    return {'proto': r.get('proto', 'tcp'), 'host': r['host'], 'unit': r['unit']}


def same(a, b):
    """the same port of this computer"""
    return (a['proto'], a['host']) == (b['proto'], b['host'])


def problem(proto, port):
    """why this computer can't listen on the port, or None. Found by trying, since the rules differ between systems."""
    kind = socket.SOCK_STREAM if proto == 'tcp' else socket.SOCK_DGRAM
    if sys.platform != 'win32' and proto == 'tcp':
        # macOS lets a second program listen on 127.0.0.1 next to one that listens on all addresses, and takes its connections
        with socket.socket() as s:
            s.settimeout(.5)
            if s.connect_ex(('127.0.0.1', port)) == 0: return f'Port {port} is already used by another program on this computer.'
    with socket.socket(socket.AF_INET, kind) as s:
        if sys.platform == 'win32': s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        elif proto == 'tcp': s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)      # connections that just ended don't count
        try: s.bind(('127.0.0.1', port))
        except OSError as e:
            if e.errno in (errno.EACCES, errno.EPERM) or getattr(e, 'winerror', 0) == 10013:
                return (f'Port {port} is used by another program on this computer, or Windows reserves it.' if sys.platform == 'win32' else
                        f'This computer does not let normal programs listen on port {port} (ports below 1024 are reserved).')
            return f'Port {port} is already used by another program on this computer.'
    return None


def suggest(proto, unit, taken=()):
    """a port of this computer for a port of the unit: the same one, or for the reserved ones 8000 more (22: 8022, 80: 8080)"""
    first = unit if unit >= 1024 else unit + 8000
    for port in [first, *range(first + 10000, first + 10050), *range(18000, 18400)]:
        if port <= 65535 and port not in taken and not problem(proto, port): return port
    return None


def argument(r):
    return f"{r['proto']}:127.0.0.1:{r['host']}-{UNIT}:{r['unit']}"


def netdev():
    """for run.py: the hostfwd options of the entries that can work (QEMU does not start with a port that is in use)"""
    out = ''
    for r in load():
        why = problem(r['proto'], r['host'])
        if why: print(f"[run] port forwarding {r['host']} -> {r['unit']} left out: {why}", flush=True)
        else: out += ',hostfwd=' + argument(r)
    return out


def active(usernet):
    """the forwarded ports in the answer to QEMU's "info usernet" """
    return [{'proto': p.lower(), 'host': int(h), 'unit': int(u)} for p, h, u in
            re.findall(r'(TCP|UDP)\[HOST_FORWARD\]\s+\S+\s+\S+\s+(\d+)\s+\S+\s+(\d+)', usernet)]


def listening(netstat):
    """the unit's open TCP ports from its netstat: [{'port', 'name', 'local': only programs in the unit can connect}]"""
    found = {}
    for address, port in re.findall(r'^tcp\S*\s+\d+\s+\d+\s+(\S+)\.(\d+)\s+\S+\s+LISTEN', netstat, re.M):
        found[int(port)] = found.get(int(port), True) and address.startswith('127.')
    return [{'port': p, 'name': KNOWN.get(p, ''), 'local': local} for p, local in sorted(found.items())]


def firewall(info, rules):
    """what SYNC's firewall lets in over Wi-Fi: [(proto, first, last port)], or None when it stops nothing. SYNC switches it on when
    Wi-Fi is connected on its screen."""
    if not re.search(r'^Status: Enabled', info, re.M) or not re.search(r'^block .*\bin on tiw_sta0 all', rules, re.M): return None
    names, out = {'ftp': 21, 'ssh': 22, 'telnet': 23, 'domain': 53, 'http': 80, 'https': 443}, []
    for proto, ports in re.findall(r'^pass in (?:quick )?on tiw_sta0 (?:inet )?proto (tcp|udp) from any to any(?: port (?:= )?(\S+))?', rules, re.M):
        first, _, last = ports.partition(':')
        first = names.get(first, first)
        if not ports: out.append((proto, 1, 65535))
        elif str(first).isdigit(): out.append((proto, int(first), int(last) if last.isdigit() else int(first)))
    return out


def blocked(allowed, proto, port):
    return allowed is not None and not any(p == proto and a <= port <= b for p, a, b in allowed)


def connected(routes):
    """is the unit's Wi-Fi connected? (its way out goes over the Wi-Fi chip)"""
    return bool(re.search(r'^default\s.*\btiw_sta0\s*$', routes, re.M))

#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run commands in the guest root shell: sh.py 'cmd' ['cmd2' ...]  (timeout via SH_TIMEOUT)"""
import socket, sys, time, os, re
s = socket.socket(socket.AF_UNIX); s.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'out', os.environ.get('SH_SOCK', 'shell2.sock')))
s.settimeout(0.3); T = float(os.environ.get('SH_TIMEOUT', '30'))
def drain(until=None, t=T):
    buf = b''; end = time.time() + t
    while time.time() < end:
        try:
            d = s.recv(65536)
            if d: buf += d; continue
        except socket.timeout: pass
        if until and until in buf: break
    return buf.decode('latin1')
drain(t=0.5)
for c in sys.argv[1:]:
    n = int(time.time()*1000); mark = '__END_%d__' % n
    s.sendall((c + f'; echo __END_""{n}__\r').encode())
    o = drain(until=(mark + '\r').encode())
    o = o.replace('\r', '')
    o = o.split('\n', 1)[-1]   # strip echo of command
    print(o.split(mark)[0].rstrip() if mark in o else o + '\n[timeout]')

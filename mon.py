#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
import socket,time,sys,re,os
import hostipc
s=hostipc.connect('monitor', 1)
def cmd(c):
    s.sendall((c+'\n').encode()); time.sleep(0.6); o=b''
    try:
        while True: o+=s.recv(1<<20)
    except Exception: pass
    o=re.sub(rb'\x1b\[[0-9;]*[A-Za-z]',b'',o).decode('latin1')
    return o.split('\n',1)[1] if '\n' in o else o
cmd('')
for c in sys.argv[1:]: print(cmd(c))

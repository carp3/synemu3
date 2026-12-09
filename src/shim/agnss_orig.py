#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""agnss_orig.py RAW OUT - copy the firmware's /fs/mp/NAV/libagnss.so.1 out of the eMMC image (QNX6 partition
type 177) as libagnsT.so.1 with its DT_SONAME renamed to match. The GNSS stand-in (agnss.c) takes the name
libagnss.so.1 and depends on this copy for everything it does not replace."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '..', 'tools'))
import qnx6
raw, out = sys.argv[1], sys.argv[2]
with open(raw, 'rb') as f:
    vol = qnx6.Volume(f, qnx6.partition(f, 177))
    data = bytearray(vol.read(vol.lookup('NAV/libagnss.so')))   # libagnss.so.1 is a symlink to it
old, new = b'\0libagnss.so.1\0', b'\0libagnsT.so.1\0'
assert data.count(old) == 1, 'soname string not found exactly once'
data[data.index(old):data.index(old) + len(old)] = new
with open(out, 'wb') as f:
    f.write(data)
print('wrote', out, len(data))

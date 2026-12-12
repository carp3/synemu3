# SPDX-License-Identifier: GPL-2.0-or-later
import struct
def nrv2b(src, out=None, lit=None, base=0):
    """Decompress one NRV2B block (appending to out). With lit, record {output offset: base + input offset} for
    every byte stored as a literal: such bytes can be changed in the compressed stream in place."""
    out = bytearray() if out is None else out; ip = 0; bb = 0; last_off = 1
    def getbit():
        nonlocal bb, ip
        if bb & 0x7f: bb = bb*2
        else: bb = src[ip]*2 + 1; ip += 1
        return (bb >> 8) & 1
    while True:
        while getbit():
            if lit is not None: lit[len(out)] = base + ip
            out.append(src[ip]); ip += 1
        m_off = 1
        while True:
            m_off = m_off*2 + getbit()
            if getbit(): break
        if m_off == 2: m_off = last_off
        else:
            m_off = (m_off - 3)*256 + src[ip]; ip += 1
            if m_off == 0xffffffff: break
            m_off += 1; last_off = m_off
        m_len = getbit(); m_len = m_len*2 + getbit()
        if m_len == 0:
            m_len = 1
            while True:
                m_len = m_len*2 + getbit()
                if getbit(): break
            m_len += 2
        m_len += (m_off > 0xd00)
        s = len(out) - m_off
        for k in range(m_len + 1): out.append(out[s + k])
    return bytes(out)
def ifs_decompress(d, lit=None):
    """Image filesystem of a compressed IFS; lit as in nrv2b (input offsets relative to d)."""
    i = d.find(struct.pack('<I', 0x00ff7eeb))
    v = struct.unpack_from('<IHBBHHIIIIIIIII', d, i); ss = v[11]
    p = i + ss; img = bytearray()
    while p + 2 <= len(d):
        ln = (d[p] << 8) | d[p+1]; p += 2
        if ln == 0: break
        nrv2b(d[p:p+ln], img, lit, p); p += ln
    return bytes(img)

# SPDX-License-Identifier: GPL-2.0-or-later
"""Re-pack one NRV2B block of a compressed IFS to exactly its old length, so that changed bytes which are not literals
in the stream can still be patched without moving anything after the block.

Adapted from the Wi-Fi fix by A22-Alex (GitHub issue #6). Used by tools/emmc_patch.py; tools/ucl.py decodes."""

END = 0x1000002                                                # offset code that ends a block


def parse(src):
    """Tokens of one block ('L', byte) / ('M', offset, length), its decoded size and the input bytes it used."""
    ip = bb = 0; last = 1; t = []; n = 0
    def bit():
        nonlocal bb, ip
        if bb & 0x7f: bb *= 2
        else: bb = src[ip] * 2 + 1; ip += 1
        return bb >> 8 & 1
    while True:
        while bit(): t.append(('L', src[ip])); ip += 1; n += 1
        v = 1
        while True:
            v = v * 2 + bit()
            if bit(): break
        if v == 2: off = last
        else:
            off = (v - 3) * 256 + src[ip]; ip += 1
            if off == 0xffffffff: return t, n, ip
            off += 1; last = off
        l = bit() * 2; l += bit()
        if l == 0:
            l = 1
            while True:
                l = l * 2 + bit()
                if bit(): break
            l += 2
        l += off > 0xd00; t.append(('M', off, l + 1)); n += l + 1


def pack(tokens):
    out = bytearray(); pos = cnt = 0
    def bit(b):
        nonlocal pos, cnt
        if cnt % 8 == 0: pos = len(out); out.append(0)
        out[pos] |= b << (7 - cnt % 8); cnt += 1
    def gamma(v):
        bits = bin(v)[3:]
        for i, c in enumerate(bits): bit(int(c)); bit(int(i == len(bits) - 1))
    last = 1
    for t in tokens:
        if t[0] == 'L': bit(1); out.append(t[1]); continue
        _, off, n = t; bit(0)
        if off == last: gamma(2)
        else: gamma((off - 1 >> 8) + 3); out.append(off - 1 & 255); last = off
        l = n - 1 - (off > 0xd00)
        if l <= 3: bit(l >> 1); bit(l & 1)
        else: bit(0); bit(0); gamma(l - 2)
    bit(0); gamma(END); out.append(255)
    return bytes(out)


def _g(v): return 2 * (v.bit_length() - 1)

def _cost(off, n, last):
    l = n - 1 - (off > 0xd00)
    if l < 1: return 1 << 30
    return 1 + (2 if off == last else _g((off - 1 >> 8) + 3) + 8) + (2 if l <= 3 else 2 + _g(l - 2))


def best(data):
    """Near-optimal tokens for data (shortest path, one 'last offset' kept per position); matches stay in the block."""
    N = len(data); C = [1 << 30] * (N + 1); P = [None] * (N + 1); R = [1] * (N + 1); C[0] = 0; H = {}
    for i in range(N):
        c = C[i]; last = R[i]
        if c + 9 < C[i + 1]: C[i + 1] = c + 9; P[i + 1] = (i, ('L', data[i])); R[i + 1] = last
        key = data[i:i + 3]; cand = H.get(key, ()); seen = {last} if i >= last else set()
        for off in ([last] if i >= last else []) + [i - j for j in reversed(cand[-60:])]:
            if off in seen and off != last: continue
            seen.add(off); n = 0; j = i - off; lim = min(N - i, 2000)
            while n < lim and data[j + n] == data[i + n]: n += 1
            if n < 2: continue
            for k in (range(2, n + 1) if n <= 40 else [*range(2, 36), *range(36, n, 16), n - 1, n]):
                x = c + _cost(off, k, last)
                if x < C[i + k]: C[i + k] = x; P[i + k] = (i, ('M', off, k)); R[i + k] = off
        H.setdefault(key, []).append(i)
    t = []; i = N
    while i: i, k = P[i]; t.append(k)
    return t[::-1]


def to_length(tokens, data, size):
    """Write some short matches as plain bytes until the block is exactly size bytes; None if that can't be done."""
    cur = len(pack(tokens))
    if cur > size: return None
    t = list(tokens)
    for pas in (3, 2, 0):
        i = pos = 0
        while i < len(t) and cur < size:
            k = t[i]
            if k[0] == 'M' and k[2] <= 6 and size - cur > pas:
                new = t[:i] + [('L', b) for b in data[pos:pos + k[2]]] + t[i + 1:]; s = len(pack(new))
                if cur < s <= size: t = new; cur = s; pos += k[2]; i += k[2]; continue
            pos += 1 if k[0] == 'L' else k[2]; i += 1
            if pas == 3 and size - cur <= 3: break
    return pack(t) if cur == size else None


def repack(d, img, want, skip=()):
    """d: a compressed IFS, img its decoded image, want the image with changes. Re-packs every block holding a change
    (except at offsets in skip, which the caller patches as literals) to its old length; returns the new stream."""
    import struct
    changed = [k for k in range(len(img)) if want[k] != img[k] and k not in skip]
    c = bytearray(d); i = d.find(struct.pack('<I', 0x00ff7eeb))
    p = i + struct.unpack_from('<IHBBHHIIIIIIIII', d, i)[11]; pos = 0
    while changed and p + 2 <= len(d):
        ln = d[p] << 8 | d[p + 1]
        if ln == 0: break
        src = bytes(d[p + 2:p + 2 + ln]); tok, n, used = parse(src)
        here = [k for k in changed if pos <= k < pos + n]
        if here:
            if used != ln or pack(tok) != src: raise ValueError('the packer does not reproduce the original block')
            new = to_length(best(bytes(want[pos:pos + n])), bytes(want[pos:pos + n]), ln)
            if not new: raise ValueError(f'the block at {pos:#x} could not be packed to its old length')
            c[p + 2:p + 2 + ln] = new; changed = [k for k in changed if k not in here]
        pos += n; p += 2 + ln
    if changed: raise ValueError('changes outside the compressed blocks')
    return c

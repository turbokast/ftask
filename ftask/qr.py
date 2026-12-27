"""A QR code as SVG, for the phone to scan when alerts are set up on the board (alerts.py). Bytes, error correction M, versions 1 to 10
(up to 213 bytes), as ISO/IEC 18004 has them; nothing else is needed here."""
from __future__ import annotations

# version -> (error correction codewords per block, data codewords of each block), level M
_BLOCKS = {1: (10, [16]), 2: (16, [28]), 3: (26, [44]), 4: (18, [32] * 2), 5: (24, [43] * 2), 6: (16, [27] * 4), 7: (18, [31] * 4),
           8: (22, [38] * 2 + [39] * 2), 9: (22, [36] * 3 + [37] * 2), 10: (26, [43] * 4 + [44])}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_MASKS = (lambda r, c: (r + c) % 2 == 0, lambda r, c: r % 2 == 0, lambda r, c: c % 3 == 0, lambda r, c: (r + c) % 3 == 0,
          lambda r, c: (r // 2 + c // 3) % 2 == 0, lambda r, c: r * c % 2 + r * c % 3 == 0, lambda r, c: (r * c % 2 + r * c % 3) % 2 == 0,
          lambda r, c: ((r + c) % 2 + r * c % 3) % 2 == 0)

_EXP = [1] * 512
for _i in range(1, 512):
    _EXP[_i] = _EXP[_i - 1] << 1 ^ (0x11D if _EXP[_i - 1] & 128 else 0)
_LOG = {_EXP[_i]: _i for _i in range(255)}


def _mul(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _ecc(data, n):
    gen = [1]
    for i in range(n):
        gen = [a ^ _mul(b, _EXP[i]) for a, b in zip(gen + [0], [0] + gen)]
    rem = list(data) + [0] * n
    for i in range(len(data)):
        f = rem[i]
        for j, g in enumerate(gen):
            rem[i + j] ^= _mul(g, f)
    return rem[len(data):]


def _bch(value, poly, bits):
    v = value << bits
    while v.bit_length() > bits:
        v ^= poly << (v.bit_length() - bits - 1)
    return value << bits | v


def _codewords(data, version):
    n, sizes = _BLOCKS[version]
    count = 8 if version < 10 else 16
    bits = "0100" + format(len(data), f"0{count}b") + "".join(format(b, "08b") for b in data)
    room = sum(sizes) * 8
    bits += "0" * min(4, room - len(bits))
    bits += "0" * (-len(bits) % 8)
    words = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    words += [(0xEC, 0x11)[i % 2] for i in range(sum(sizes) - len(words))]
    blocks, at = [], 0
    for s in sizes:
        blocks.append(words[at:at + s])
        at += s
    eccs = [_ecc(b, n) for b in blocks]
    return [b[i] for i in range(max(sizes)) for b in blocks if i < len(b)] + [e[i] for i in range(n) for e in eccs]


def _penalty(m):
    size, total = len(m), 0
    for rows in (m, list(zip(*m))):
        for row in rows:
            line = "".join("1" if x else "0" for x in row)
            run = 1
            for a, b in zip(line, line[1:] + "x"):
                if a == b:
                    run += 1
                else:
                    total += run - 2 if run >= 5 else 0
                    run = 1
            for i in range(size - 10):
                total += 40 * (line[i:i + 11] in ("10111010000", "00001011101"))
    total += 3 * sum(m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1] for r in range(size - 1) for c in range(size - 1))
    dark = sum(map(sum, m)) * 100 / size ** 2
    return total + 10 * int(abs(dark - 50) // 5)


def matrix(text: str) -> list:
    """Rows of booleans (dark), without the quiet zone."""
    data = text.encode("utf-8")
    version = next((v for v, (_, s) in _BLOCKS.items() if len(data) + (2 if v < 10 else 3) <= sum(s)), None)
    if version is None:
        raise ValueError("too long for this QR code")
    size = 17 + 4 * version
    m = [[False] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    def put(r, c, dark):
        if 0 <= r < size and 0 <= c < size:
            m[r][c], fixed[r][c] = bool(dark), True
    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for r0, c0 in ((3, 3), (3, size - 4), (size - 4, 3)):
        for r in range(-4, 5):
            for c in range(-4, 5):
                put(r0 + r, c0 + c, max(abs(r), abs(c)) not in (2, 4))
    spots = _ALIGN[version]
    for r0 in spots:
        for c0 in spots:
            if (r0, c0) not in ((6, 6), (6, size - 7), (size - 7, 6)):
                for r in range(-2, 3):
                    for c in range(-2, 3):
                        put(r0 + r, c0 + c, max(abs(r), abs(c)) != 1)

    def put_format(mask):
        f = _bch(0b00 << 3 | mask, 0x537, 10) ^ 0x5412          # 00 = level M
        for i in range(15):
            bit = f >> i & 1
            put(*((i, 8) if i < 6 else (i + 1, 8) if i < 8 else (size - 15 + i, 8)), bit)
            put(*((8, size - 1 - i) if i < 8 else (8, 7) if i == 8 else (8, 14 - i)), bit)
        put(size - 8, 8, True)
    put_format(0)
    if version >= 7:
        v = _bch(version, 0x1F25, 12)
        for i in range(18):
            put(i // 3, size - 11 + i % 3, v >> i & 1)
            put(size - 11 + i % 3, i // 3, v >> i & 1)
    bits = "".join(format(w, "08b") for w in _codewords(data, version))
    at, up = 0, True
    for right in range(size - 1, 0, -2):
        right -= right <= 6
        for r in (range(size - 1, -1, -1) if up else range(size)):
            for c in (right, right - 1):
                if not fixed[r][c]:
                    m[r][c] = at < len(bits) and bits[at] == "1"
                    at += 1
        up = not up
    plain, best = [row[:] for row in m], None
    for k, mask in enumerate(_MASKS):
        m[:] = [[x if fixed[r][c] else x ^ mask(r, c) for c, x in enumerate(row)] for r, row in enumerate(plain)]
        put_format(k)
        score = _penalty(m)
        if best is None or score < best[0]:
            best = (score, [row[:] for row in m])
    return best[1]


def svg(text: str) -> str:
    m = matrix(text)
    size = len(m) + 8
    path = "".join(f"M{c + 4} {r + 4}h1v1h-1z" for r, row in enumerate(m) for c, x in enumerate(row) if x)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" shape-rendering="crispEdges" role="img" aria-label="QR code">'
            f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{path}" fill="#000"/></svg>')

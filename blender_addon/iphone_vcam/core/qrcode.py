# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimal QR code encoder (byte mode, error correction M, versions 1-6). No bpy.

Enough for a connection link such as "iphvcam://192.168.0.33:9100" (up to 106 bytes).
Follows ISO/IEC 18004; structure after Project Nayuki's reference description
(algorithm only, no code copied).
"""

# version: (data codewords per block, number of blocks, EC codewords per block), level M
_BLOCKS_M = {1: (16, 1, 10), 2: (28, 1, 16), 3: (44, 1, 26), 4: (32, 2, 18), 5: (43, 2, 24), 6: (27, 4, 16)}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34]}
_ECL_M_BITS = 0  # format bits for level M


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _codewords(data, version):
    per_block, blocks, ec_len = _BLOCKS_M[version]
    capacity = per_block * blocks
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in reversed(range(8))]
    for byte in data:
        bits += [(byte >> i) & 1 for i in reversed(range(8))]
    bits += [0] * min(4, capacity * 8 - len(bits))   # terminator
    bits += [0] * (-len(bits) % 8)
    words = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(words) < capacity:
        words.append(pad)
        pad ^= 0xEC ^ 0x11
    divisor = _rs_divisor(ec_len)
    data_blocks = [words[i * per_block:(i + 1) * per_block] for i in range(blocks)]
    ec_blocks = [_rs_remainder(b, divisor) for b in data_blocks]
    out = [b[i] for i in range(per_block) for b in data_blocks]
    out += [b[i] for i in range(ec_len) for b in ec_blocks]
    return out


class _Grid:
    def __init__(self, version):
        self.size = version * 4 + 17
        self.m = [[False] * self.size for _ in range(self.size)]
        self.fn = [[False] * self.size for _ in range(self.size)]   # function modules (not data)

    def set_fn(self, x, y, dark):
        self.m[y][x] = dark
        self.fn[y][x] = True


def _draw_function_patterns(g, version):
    n = g.size
    for i in range(n):
        g.set_fn(6, i, i % 2 == 0)
        g.set_fn(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < n and 0 <= y < n:
                    g.set_fn(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[version]
    for ax in pos:
        for ay in pos:
            if (ax, ay) in ((6, 6), (6, pos[-1]), (pos[-1], 6)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    g.set_fn(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
    _draw_format(g, 0)  # reserve the format areas; real bits drawn after masking


def _draw_format(g, mask):
    data = _ECL_M_BITS << 3 | mask
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    bits = (data << 10 | rem) ^ 0x5412
    bit = lambda i: (bits >> i) & 1 == 1  # noqa: E731
    n = g.size
    for i in range(6):
        g.set_fn(8, i, bit(i))
    g.set_fn(8, 7, bit(6))
    g.set_fn(8, 8, bit(7))
    g.set_fn(7, 8, bit(8))
    for i in range(9, 15):
        g.set_fn(14 - i, 8, bit(i))
    for i in range(8):
        g.set_fn(n - 1 - i, 8, bit(i))
    for i in range(8, 15):
        g.set_fn(8, n - 15 + i, bit(i))
    g.set_fn(8, n - 8, True)  # dark module


def _draw_codewords(g, words):
    n = g.size
    i, total = 0, len(words) * 8
    right = n - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(n):
            for j in range(2):
                x = right - j
                upward = ((right + 1) & 2) == 0
                y = n - 1 - vert if upward else vert
                if not g.fn[y][x] and i < total:
                    g.m[y][x] = (words[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1
        right -= 2


_MASKS = [
    lambda x, y: (x + y) % 2 == 0,
    lambda x, y: y % 2 == 0,
    lambda x, y: x % 3 == 0,
    lambda x, y: (x + y) % 3 == 0,
    lambda x, y: (x // 3 + y // 2) % 2 == 0,
    lambda x, y: x * y % 2 + x * y % 3 == 0,
    lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
    lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0,
]


def _apply_mask(g, mask):
    f = _MASKS[mask]
    for y in range(g.size):
        for x in range(g.size):
            if not g.fn[y][x] and f(x, y):
                g.m[y][x] = not g.m[y][x]


def _penalty(m):
    n = len(m)
    score = 0
    lines = [row for row in m] + [[m[y][x] for y in range(n)] for x in range(n)]
    finder_like = ([True, False, True, True, True, False, True, False, False, False, False],
                   [False, False, False, False, True, False, True, True, True, False, True])
    for line in lines:
        run, prev = 0, None
        for v in line:
            if v == prev:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run, prev = 1, v
        if run >= 5:
            score += run - 2
        for k in range(n - 10):
            if line[k:k + 11] in finder_like:
                score += 40
    for y in range(n - 1):
        for x in range(n - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    score += abs(dark * 20 - n * n * 10) // (n * n) * 10
    return score


def encode(text):
    """Text (UTF-8) -> square matrix of bools, True = dark, without the quiet zone."""
    data = text.encode("utf-8")
    version = next((v for v, (per, blocks, _) in _BLOCKS_M.items() if len(data) + 2 <= per * blocks), None)
    if version is None:
        raise ValueError(f"text too long for this QR encoder ({len(data)} bytes, max 106)")
    words = _codewords(data, version)
    best = None
    for mask in range(8):
        g = _Grid(version)
        _draw_function_patterns(g, version)
        _draw_codewords(g, words)
        _apply_mask(g, mask)
        _draw_format(g, mask)
        score = _penalty(g.m)
        if best is None or score < best[0]:
            best = (score, g.m)
    return best[1]


def to_pixels(matrix, module_px=6, quiet=4):
    """Matrix -> (size_px, flat RGBA floats bottom row first) for a Blender preview icon."""
    n = len(matrix) + 2 * quiet
    size = n * module_px
    pixels = []
    for py in range(size):
        y = n - 1 - py // module_px - quiet          # Blender images start at the bottom
        for px in range(size):
            x = px // module_px - quiet
            dark = 0 <= y < len(matrix) and 0 <= x < len(matrix) and matrix[y][x]
            v = 0.0 if dark else 1.0
            pixels += (v, v, v, 1.0)
    return size, pixels

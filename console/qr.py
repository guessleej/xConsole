"""QR碼編碼：位元組模式、錯誤更正等級M、版本1～10（最長213個位元組），夠放配對用的網址。

自己產生，配對碼才不必交給外部服務畫圖。回傳黑白矩陣，畫面自己畫成SVG。
"""

# 版本 → (總碼字, 每塊的錯誤更正碼字, 塊數, 校正圖形的中心座標)
_VER = {1: (26, 10, 1, ()), 2: (44, 16, 1, (6, 18)), 3: (70, 26, 1, (6, 22)), 4: (100, 18, 2, (6, 26)), 5: (134, 24, 2, (6, 30)),
        6: (172, 16, 4, (6, 34)), 7: (196, 18, 4, (6, 22, 38)), 8: (242, 22, 4, (6, 24, 42)), 9: (292, 22, 5, (6, 26, 46)),
        10: (346, 26, 5, (6, 28, 50))}
_MASK = (lambda y, x: (y + x) % 2 == 0, lambda y, x: y % 2 == 0, lambda y, x: x % 3 == 0, lambda y, x: (y + x) % 3 == 0,
         lambda y, x: (y // 2 + x // 3) % 2 == 0, lambda y, x: y * x % 2 + y * x % 3 == 0,
         lambda y, x: (y * x % 2 + y * x % 3) % 2 == 0, lambda y, x: ((y + x) % 2 + y * x % 3) % 2 == 0)
_RUN_A, _RUN_B = (1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0), (0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1)

_EXP, _LOG = [0] * 512, [0] * 256
_v = 1
for _i in range(255):
    _EXP[_i] = _EXP[_i + 255] = _v
    _LOG[_v] = _i
    _v = (_v << 1) ^ (0x11D if _v & 0x80 else 0)


def _mul(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def ecc(data, n):
    """Reed-Solomon的n個錯誤更正碼字。"""
    gen = [1]
    for i in range(n):
        nxt = [0] * (len(gen) + 1)
        for k, c in enumerate(gen):
            nxt[k] ^= c
            nxt[k + 1] ^= _mul(c, _EXP[i])
        gen = nxt
    rem = [0] * n
    for byte in data:
        f = byte ^ rem[0]
        rem = [r ^ _mul(g, f) for r, g in zip(rem[1:] + [0], gen[1:])]
    return rem


def _bch(value, poly, bits):
    rem = value << bits
    while rem.bit_length() > bits:
        rem ^= poly << (rem.bit_length() - bits - 1)
    return value << bits | rem


def format_bits(mask):
    return _bch(mask, 0x537, 10) ^ 0x5412            # 等級M的代碼是00，前兩個位元不必另外填


def _codewords(raw, ver):
    total, per, blocks, _ = _VER[ver]
    room = total - per * blocks
    size = 16 if ver > 9 else 8
    bits = "0100" + format(len(raw), f"0{size}b") + "".join(format(b, "08b") for b in raw)
    bits += "0" * min(4, room * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * room
    data = data[:room]
    short, extra = divmod(room, blocks)
    parts, at = [], 0
    for b in range(blocks):
        n = short + (b >= blocks - extra)
        parts.append(data[at:at + n])
        at += n
    tails = [ecc(p, per) for p in parts]
    return [p[i] for i in range(short + 1) for p in parts if i < len(p)] + [t[i] for i in range(per) for t in tails]


def _base(ver):
    """固定圖形。None是還沒填的位置。"""
    n = 17 + 4 * ver
    m = [[None] * n for _ in range(n)]
    for cy, cx in ((3, 3), (3, n - 4), (n - 4, 3)):
        for y in range(cy - 4, cy + 5):
            for x in range(cx - 4, cx + 5):
                if 0 <= y < n and 0 <= x < n:
                    m[y][x] = max(abs(y - cy), abs(x - cx)) not in (2, 4)
    centers = _VER[ver][3]
    for cy in centers:
        for cx in centers:
            if m[cy][cx] is None:
                for y in range(cy - 2, cy + 3):
                    for x in range(cx - 2, cx + 3):
                        m[y][x] = max(abs(y - cy), abs(x - cx)) != 1
    for i in range(8, n - 8):
        m[6][i] = m[i][6] = i % 2 == 0
    _format(m, 0)
    if ver > 6:
        v = _bch(ver, 0x1F25, 12)
        for i in range(18):
            m[i // 3][n - 11 + i % 3] = m[n - 11 + i % 3][i // 3] = bool(v >> i & 1)
    return m


def _format(m, mask):
    n, v = len(m), format_bits(mask)
    for i in range(15):
        bit = bool(v >> i & 1)
        m[i if i < 6 else i + 1 if i < 8 else n - 15 + i][8] = bit
        m[8][n - 1 - i if i < 8 else 7 if i == 8 else 14 - i] = bit
    m[n - 8][8] = True


def _penalty(m):
    n, score = len(m), 0
    for lines in (m, list(zip(*m))):
        for line in lines:
            run, last = 0, None
            for v in (*line, None):
                if v == last:
                    run += 1
                    continue
                if run >= 5:
                    score += run - 2
                run, last = 1, v
            row = tuple(int(v) for v in line)
            score += 40 * sum(row[i:i + 11] in (_RUN_A, _RUN_B) for i in range(n - 10))
    score += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] for y in range(n - 1) for x in range(n - 1))
    dark = sum(map(sum, m))
    return score + 10 * (abs(dark * 20 - n * n * 10) // (n * n))


def matrix(text, mask=None):
    """內容 → [[黑不黑]]，不含外圍留白（畫的人要留4格）。mask給定時不自動挑遮罩。"""
    raw = text.encode()
    ver = next((v for v, (total, per, blocks, _) in _VER.items() if len(raw) + (3 if v > 9 else 2) <= total - per * blocks), None)
    if ver is None:
        raise ValueError("內容太長，放不進QR碼")
    words = _codewords(raw, ver)
    bits = [b >> i & 1 for b in words for i in range(7, -1, -1)]
    base = _base(ver)
    n = len(base)
    spots = []
    col, up = n - 1, True
    while col > 0:
        col -= col == 6
        for y in (range(n - 1, -1, -1) if up else range(n)):
            spots += [(y, x) for x in (col, col - 1) if base[y][x] is None]
        col, up = col - 2, not up
    bits += [0] * (len(spots) - len(bits))

    def drawn(k):
        m = [list(row) for row in base]
        for (y, x), b in zip(spots, bits):
            m[y][x] = bool(b) != _MASK[k](y, x)
        _format(m, k)
        return m
    return drawn(mask) if mask is not None else min((drawn(k) for k in range(8)), key=_penalty)

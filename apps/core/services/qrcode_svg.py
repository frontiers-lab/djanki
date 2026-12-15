"""Minimal dependency-free QR encoder (byte mode, error level M) rendering SVG.

Only what TOTP enrollment needs: encode a short ASCII/UTF-8 string such as an
``otpauth://`` URI at versions 1-10 with a fixed mask (mask 0 is always a
valid choice; the format information declares it). Keeping this in-tree
avoids adding a QR dependency for one enrollment screen.
"""

from __future__ import annotations

# version -> (EC codewords per block, ((block count, data codewords each), ...))
_BLOCKS_M = {
    1: (10, ((1, 16),)),
    2: (16, ((1, 28),)),
    3: (26, ((1, 44),)),
    4: (18, ((2, 32),)),
    5: (24, ((2, 43),)),
    6: (16, ((4, 27),)),
    7: (18, ((4, 31),)),
    8: (22, ((2, 38), (2, 39))),
    9: (22, ((3, 36), (2, 37))),
    10: (26, ((4, 43), (1, 44))),
}
_REMAINDER_BITS = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}
_ALIGNMENT = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
}

_EXP = [0] * 512
_LOG = [0] * 256
_value = 1
for _i in range(255):
    _EXP[_i] = _value
    _LOG[_value] = _i
    _value <<= 1
    if _value & 0x100:
        _value ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    """Multiply two GF(256) values."""
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_divisor(degree: int) -> list[int]:
    """Return the Reed-Solomon generator polynomial coefficients."""
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for i in range(len(result)):
            result[i] = _gf_mul(result[i], root)
            if i + 1 < len(result):
                result[i] ^= result[i + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data: bytes, divisor: list[int]) -> bytes:
    """Return the Reed-Solomon error-correction codewords for ``data``."""
    result = [0] * len(divisor)
    for byte in data:
        factor = byte ^ result.pop(0)
        result.append(0)
        for i, coefficient in enumerate(divisor):
            result[i] ^= _gf_mul(coefficient, factor)
    return bytes(result)


def _data_codewords(payload: bytes, version: int) -> bytes:
    """Encode ``payload`` as padded byte-mode data codewords for ``version``."""
    capacity = sum(count * size for count, size in _BLOCKS_M[version][1])
    bits: list[int] = []

    def append(value: int, length: int) -> None:
        bits.extend((value >> shift) & 1 for shift in range(length - 1, -1, -1))

    append(0b0100, 4)
    append(len(payload), 16 if version >= 10 else 8)
    for byte in payload:
        append(byte, 8)
    append(0, min(4, capacity * 8 - len(bits)))
    append(0, (-len(bits)) % 8)
    pads = (0xEC, 0x11)
    index = 0
    while len(bits) < capacity * 8:
        append(pads[index % 2], 8)
        index += 1
    return bytes(
        sum(bit << (7 - offset) for offset, bit in enumerate(bits[start : start + 8]))
        for start in range(0, len(bits), 8)
    )


def _interleaved_codewords(payload: bytes, version: int) -> bytes:
    """Return data and EC codewords interleaved block by block."""
    ec_length, groups = _BLOCKS_M[version]
    data = _data_codewords(payload, version)
    divisor = _rs_divisor(ec_length)
    blocks: list[bytes] = []
    offset = 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(data[offset : offset + size])
            offset += size
    ecc = [_rs_remainder(block, divisor) for block in blocks]
    result = bytearray()
    for i in range(max(len(block) for block in blocks)):
        for block in blocks:
            if i < len(block):
                result.append(block[i])
    for i in range(ec_length):
        for block_ecc in ecc:
            result.append(block_ecc[i])
    return bytes(result)


def qr_matrix(text: str) -> list[list[bool]]:
    """Return the QR module matrix (True = dark) for ``text`` at level M.

    Raises:
        ValueError: If the text does not fit in version 10-M byte mode.
    """
    payload = text.encode("utf-8")
    version = None
    for candidate in sorted(_BLOCKS_M):
        capacity = sum(count * size for count, size in _BLOCKS_M[candidate][1])
        header_bits = 4 + (16 if candidate >= 10 else 8)
        if header_bits + len(payload) * 8 <= capacity * 8:
            version = candidate
            break
    if version is None:
        raise ValueError("Text is too long for a version 10-M QR code")

    size = version * 4 + 17
    modules: list[list[bool | None]] = [[None] * size for _ in range(size)]

    def set_module(x: int, y: int, dark: bool) -> None:
        if 0 <= x < size and 0 <= y < size:
            modules[y][x] = dark

    # Timing patterns.
    for i in range(size):
        set_module(6, i, i % 2 == 0)
        set_module(i, 6, i % 2 == 0)
    # Finder patterns with separators.
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                dist = max(abs(dx), abs(dy))
                set_module(cx + dx, cy + dy, dist != 2 and dist != 4)
    # Alignment patterns.
    centers = _ALIGNMENT[version]
    for cy in centers:
        for cx in centers:
            if modules[cy][cx] is not None:
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    set_module(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    # Reserve format information (filled after data placement) and dark module.
    for i in range(6):
        set_module(8, i, False)
        set_module(i, 8, False)
    set_module(8, 7, False)
    set_module(8, 8, False)
    set_module(7, 8, False)
    for i in range(8):
        set_module(size - 1 - i, 8, False)
        set_module(8, size - 1 - i, False)
    set_module(8, size - 8, True)
    # Reserve version information areas.
    if version >= 7:
        for i in range(18):
            set_module(size - 11 + i % 3, i // 3, False)
            set_module(i // 3, size - 11 + i % 3, False)

    codewords = _interleaved_codewords(payload, version)
    bits: list[int] = []
    for byte in codewords:
        bits.extend((byte >> shift) & 1 for shift in range(7, -1, -1))
    bits.extend([0] * _REMAINDER_BITS[version])

    # Place data bits in the standard two-column zigzag, applying mask 0.
    index = 0
    upward = True
    x = size - 1
    while x >= 1:
        if x == 6:
            x = 5
        rows = range(size - 1, -1, -1) if upward else range(size)
        for y in rows:
            for dx in (0, -1):
                if modules[y][x + dx] is None:
                    bit = bits[index] if index < len(bits) else 0
                    index += 1
                    if (x + dx + y) % 2 == 0:  # mask 0
                        bit ^= 1
                    modules[y][x + dx] = bool(bit)
        upward = not upward
        x -= 2

    # Format information: level M (00) + mask 0, BCH(15,5), XOR mask.
    data = 0b00000
    remainder = data
    for _ in range(10):
        remainder = (remainder << 1) ^ ((remainder >> 9) * 0x537)
    format_bits = ((data << 10) | remainder) ^ 0x5412

    def format_bit(i: int) -> bool:
        return bool((format_bits >> i) & 1)

    for i in range(6):
        set_module(8, i, format_bit(i))
    set_module(8, 7, format_bit(6))
    set_module(8, 8, format_bit(7))
    set_module(7, 8, format_bit(8))
    for i in range(9, 15):
        set_module(14 - i, 8, format_bit(i))
    for i in range(8):
        set_module(size - 1 - i, 8, format_bit(i))
    for i in range(8, 15):
        set_module(8, size - 15 + i, format_bit(i))
    set_module(8, size - 8, True)

    # Version information for version 7 and above: BCH(18,6).
    if version >= 7:
        remainder = version
        for _ in range(12):
            remainder = (remainder << 1) ^ ((remainder >> 11) * 0x1F25)
        version_bits = (version << 12) | remainder
        for i in range(18):
            bit = bool((version_bits >> i) & 1)
            set_module(size - 11 + i % 3, i // 3, bit)
            set_module(i // 3, size - 11 + i % 3, bit)

    return [[bool(cell) for cell in row] for row in modules]


def qr_svg(text: str, *, scale: int = 6, border: int = 4) -> str:
    """Return an inline SVG string encoding ``text`` as a QR code."""
    matrix = qr_matrix(text)
    size = len(matrix)
    dimension = (size + border * 2) * scale
    path: list[str] = []
    for y, row in enumerate(matrix):
        x = 0
        while x < size:
            if row[x]:
                start = x
                while x < size and row[x]:
                    x += 1
                path.append(
                    f"M{(start + border) * scale} {(y + border) * scale}"
                    f"h{(x - start) * scale}v{scale}h{-(x - start) * scale}z"
                )
            else:
                x += 1
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{dimension}" '
        f'height="{dimension}" viewBox="0 0 {dimension} {dimension}" '
        f'role="img" aria-label="QR code">'
        f'<rect width="{dimension}" height="{dimension}" fill="#fff"/>'
        f'<path d="{"".join(path)}" fill="#000"/></svg>'
    )

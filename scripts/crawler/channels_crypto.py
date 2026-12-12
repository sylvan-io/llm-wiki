"""WeChat Channels (视频号) media decryption helpers.

Channels encrypts only the first 131072 bytes of some videos with an ISAAC64
keystream seeded by the feed's decimal ``decodeKey``. The rest is plain data.
"""

from __future__ import annotations

from pathlib import Path

DEFAULT_ENCRYPTED_BYTES = 131072

_GOLDEN = 0x9E3779B97F4A7C13
_MASK = (1 << 64) - 1


def _mix(
    a: int, b: int, c: int, d: int, e: int, f: int, g: int, h: int
) -> tuple[int, int, int, int, int, int, int, int]:
    a = (a - e) & _MASK
    f = (f ^ (h >> 9)) & _MASK
    h = (h + a) & _MASK
    b = (b - f) & _MASK
    g = (g ^ ((a << 9) & _MASK)) & _MASK
    a = (a + b) & _MASK
    c = (c - g) & _MASK
    h = (h ^ (b >> 23)) & _MASK
    b = (b + c) & _MASK
    d = (d - h) & _MASK
    a = (a ^ ((c << 15) & _MASK)) & _MASK
    c = (c + d) & _MASK
    e = (e - a) & _MASK
    b = (b ^ (d >> 14)) & _MASK
    d = (d + e) & _MASK
    f = (f - b) & _MASK
    c = (c ^ ((e << 20) & _MASK)) & _MASK
    e = (e + f) & _MASK
    g = (g - c) & _MASK
    d = (d ^ (f >> 17)) & _MASK
    f = (f + g) & _MASK
    h = (h - d) & _MASK
    e = (e ^ ((g << 14) & _MASK)) & _MASK
    g = (g + h) & _MASK
    return a, b, c, d, e, f, g, h


class _Isaac64:
    """Bit-exact ISAAC64 generator seeded with one uint64."""

    def __init__(self, key: int) -> None:
        self.mm: list[int] = [0] * 256
        self.seed: list[int] = [0] * 256
        self.seed[0] = key & _MASK
        self.aa = 0
        self.bb = 0
        self.cc = 0
        self._rand_count = 0

        a = b = c = d = e = f = g = h = _GOLDEN
        for _ in range(4):
            a, b, c, d, e, f, g, h = _mix(a, b, c, d, e, f, g, h)

        for i in range(0, 256, 8):
            a = (a + self.seed[i]) & _MASK
            b = (b + self.seed[i + 1]) & _MASK
            c = (c + self.seed[i + 2]) & _MASK
            d = (d + self.seed[i + 3]) & _MASK
            e = (e + self.seed[i + 4]) & _MASK
            f = (f + self.seed[i + 5]) & _MASK
            g = (g + self.seed[i + 6]) & _MASK
            h = (h + self.seed[i + 7]) & _MASK
            a, b, c, d, e, f, g, h = _mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]

        for i in range(0, 256, 8):
            a = (a + self.mm[i]) & _MASK
            b = (b + self.mm[i + 1]) & _MASK
            c = (c + self.mm[i + 2]) & _MASK
            d = (d + self.mm[i + 3]) & _MASK
            e = (e + self.mm[i + 4]) & _MASK
            f = (f + self.mm[i + 5]) & _MASK
            g = (g + self.mm[i + 6]) & _MASK
            h = (h + self.mm[i + 7]) & _MASK
            a, b, c, d, e, f, g, h = _mix(a, b, c, d, e, f, g, h)
            self.mm[i : i + 8] = [a, b, c, d, e, f, g, h]

        self._generate()
        self._rand_count = 255

    def _generate(self) -> None:
        self.cc = (self.cc + 1) & _MASK
        self.bb = (self.bb + self.cc) & _MASK
        aa = self.aa
        bb = self.bb
        for i in range(256):
            x = self.mm[i]
            remainder = i % 4
            if remainder == 0:
                aa = (~(aa ^ ((aa << 21) & _MASK))) & _MASK
            elif remainder == 1:
                aa = (aa ^ (aa >> 5)) & _MASK
            elif remainder == 2:
                aa = (aa ^ ((aa << 12) & _MASK)) & _MASK
            else:
                aa = (aa ^ (aa >> 33)) & _MASK
            aa = (aa + self.mm[(i + 128) % 256]) & _MASK
            y = (self.mm[(x >> 3) % 256] + aa + bb) & _MASK
            self.mm[i] = y
            bb = (self.mm[(y >> 11) % 256] + x) & _MASK
            self.seed[i] = bb
        self.aa = aa
        self.bb = bb

    def next(self) -> int:
        value = self.seed[self._rand_count]
        if self._rand_count == 0:
            self._generate()
            self._rand_count = 255
        else:
            self._rand_count -= 1
        return value

    def keystream(self, length: int) -> bytes:
        chunks: list[bytes] = []
        remaining = length
        while remaining > 0:
            take = min(8, remaining)
            chunks.append(self.next().to_bytes(8, "big")[:take])
            remaining -= take
        return b"".join(chunks)


def _coerce_key(key: int) -> int:
    if isinstance(key, bool) or not isinstance(key, int):
        raise ValueError("decodeKey 无效")
    if key < 0 or key > _MASK:
        raise ValueError("decodeKey 超出 uint64 范围")
    return key


def parse_decode_key(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        key = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or not text.isdigit():
            return None
        key = int(text)
    else:
        try:
            key = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
    if key < 0 or key > _MASK:
        return None
    return key


def channels_keystream(key: int, length: int) -> bytes:
    return _Isaac64(_coerce_key(key)).keystream(max(0, length))


def decrypt_channels_bytes(
    data: bytes | bytearray | memoryview,
    key: int,
    *,
    encrypted_bytes: int = DEFAULT_ENCRYPTED_BYTES,
) -> bytes:
    raw = bytes(data)
    limit = min(len(raw), max(0, encrypted_bytes))
    if limit <= 0:
        return raw
    keystream = channels_keystream(key, limit)
    head = bytes(a ^ b for a, b in zip(raw[:limit], keystream))
    return head + raw[limit:]


def decrypt_channels_file(
    path: Path,
    key: int,
    *,
    encrypted_bytes: int = DEFAULT_ENCRYPTED_BYTES,
) -> bool:
    size = path.stat().st_size
    limit = min(size, max(0, encrypted_bytes))
    if limit <= 0:
        return False
    keystream = channels_keystream(key, limit)
    with path.open("r+b") as handle:
        block = bytearray(handle.read(limit))
        if len(block) != limit:
            raise ValueError("读取视频号加密文件头失败")
        for index in range(limit):
            block[index] ^= keystream[index]
        handle.seek(0)
        handle.write(block)
        handle.flush()
    return True

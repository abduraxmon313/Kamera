"""
V380 oqim paketlarini ajratish va kadrlarni yig'ish.

Paket sarlavhasi (12 bayt, upstream tahlilidan):
    [0]    0x7f
    [1]    tur: 0x28 = I-kadr (kalit), 0x29 = P-kadr, 0x18 = audio
    [3:5]  kadr nechta bo'lakdan iborat (LE uint16)
    [5:7]  shu bo'lak tartib raqami (LE uint16)
    [7:9]  payload uzunligi (LE uint16)
Birinchi bo'lak (idx 0) payload'ining boshidagi 16 bayt - metama'lumot.

Upstream'dan farqlari:
  * bo'laklar soni emas, aniq indekslar to'plami tekshiriladi (yo'qolgan bo'lak = kadr tashlanadi);
  * buffer'dan ortiqcha nusxa olinmaydi; sinxronizatsiya yo'qolsa keyingi 0x7f ga suriladi;
  * audio paketlar o'tkazib yuboriladi (1-bosqichda kerak emas).
"""

import struct
from dataclasses import dataclass
from typing import List, Optional

from .crypto import decrypt_64_80

HEADER = 12
META = 16
T_IFRAME, T_PFRAME, T_AUDIO = 0x28, 0x29, 0x18
MAX_PAYLOAD = 16384     # bundan katta payload - noto'g'ri sarlavha deb hisoblanadi
MAX_CHUNKS = 4096


@dataclass
class VideoFrame:
    data: bytes          # Annex-B (00 00 00 01 ...) shifrdan ochilgan kadr
    is_key: bool
    meta: bytes          # 16 baytli metama'lumot (formati hali o'rganilmoqda)


class PacketParser:
    def __init__(self, cipher):
        self.cipher = cipher
        self.buf = bytearray()
        self._chunks = {}
        self._total = 0
        self._is_key = False
        self.dropped_frames = 0
        self.resync_bytes = 0

    def feed(self, data: bytes) -> List[VideoFrame]:
        self.buf += data
        frames: List[VideoFrame] = []
        buf = self.buf
        pos, n = 0, len(buf)
        while n - pos >= HEADER:
            if buf[pos] != 0x7F or buf[pos + 1] not in (T_IFRAME, T_PFRAME, T_AUDIO):
                nxt = buf.find(b"\x7f", pos + 1)
                skip_to = nxt if nxt >= 0 else n
                self.resync_bytes += skip_to - pos
                pos = skip_to
                continue
            kind = buf[pos + 1]
            total, idx, plen = struct.unpack_from("<HHH", buf, pos + 3)
            if plen > MAX_PAYLOAD or total == 0 or total > MAX_CHUNKS or idx >= total:
                self.resync_bytes += 1
                pos += 1
                continue
            end = pos + HEADER + plen
            if end > n:
                break  # paketning qolgani hali kelmagan
            if kind != T_AUDIO:
                f = self._add_chunk(kind == T_IFRAME, total, idx, bytes(buf[pos + HEADER:end]))
                if f is not None:
                    frames.append(f)
            pos = end
        del buf[:pos]
        return frames

    def _add_chunk(self, is_key, total, idx, payload) -> Optional[VideoFrame]:
        if idx == 0:
            if self._chunks:
                self.dropped_frames += 1   # oldingi kadr to'liq kelmadi
            self._chunks = {0: payload}
            self._total = total
            self._is_key = is_key
        else:
            if not self._chunks or total != self._total:
                return None  # boshini ko'rmagan kadr bo'lagi
            self._chunks[idx] = payload
        if len(self._chunks) < self._total:
            return None
        parts = [self._chunks[i] for i in range(self._total)]
        self._chunks = {}
        meta, first = parts[0][:META], parts[0][META:]
        raw = first + b"".join(parts[1:])
        if self._is_key or len(raw) >= 64:
            raw = decrypt_64_80(raw, self.cipher)
        return VideoFrame(raw, self._is_key, meta)


def build_packets(frame: bytes, is_key: bool, meta: bytes, chunk: int = 1400) -> bytes:
    """Teskari amal: soxta kamera (testlar) uchun kadrni V380 paketlariga bo'lish.
    `frame` allaqachon shifrlangan bo'lishi kerak."""
    body = meta[:META].ljust(META, b"\0") + frame
    pieces = [body[i:i + chunk] for i in range(0, len(body), chunk)] or [b""]
    out = bytearray()
    for i, p in enumerate(pieces):
        out += bytes([0x7F, T_IFRAME if is_key else T_PFRAME, 0])
        out += struct.pack("<HHH", len(pieces), i, len(p)) + b"\0\0\0" + p
    return bytes(out)

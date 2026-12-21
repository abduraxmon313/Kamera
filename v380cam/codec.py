"""Annex-B oqimidan codec'ni (H.264 yoki H.265) aniqlash."""

from typing import Iterator, Optional


def iter_nals(data: bytes) -> Iterator[bytes]:
    i, n = 0, len(data)
    starts = []
    while True:
        j = data.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        starts.append(j + 3)
        i = j + 3
    for k, s in enumerate(starts):
        e = starts[k + 1] - 3 if k + 1 < len(starts) else n
        nal = data[s:e]
        while nal.endswith(b"\x00") and k + 1 < len(starts):
            nal = nal[:-1]   # 4 baytli start code'ning boshidagi 00
        if nal:
            yield nal


def detect_codec(data: bytes) -> Optional[str]:
    """'h264', 'hevc' yoki None (aniqlab bo'lmasa). Kalit kadr berilsa ishonchli."""
    h264 = hevc = 0
    for nal in iter_nals(data):
        b0 = nal[0]
        if b0 & 0x80:
            continue  # forbidden bit
        t264 = b0 & 0x1F
        if t264 in (7, 8) and (b0 >> 5) != 0:
            h264 += 2                       # SPS/PPS
        elif t264 == 5:
            h264 += 1                       # IDR
        if len(nal) > 1 and nal[1] == 0x01:
            t265 = (b0 >> 1) & 0x3F
            if t265 in (32, 33, 34):
                hevc += 2                   # VPS/SPS/PPS
            elif t265 in (19, 20, 21):
                hevc += 1
    if h264 == hevc == 0:
        return None
    return "h264" if h264 > hevc else "hevc"


def describe(codec: Optional[str]) -> str:
    return {"h264": "H.264 (AVC)", "hevc": "H.265 (HEVC)"}.get(codec, "aniqlanmadi")

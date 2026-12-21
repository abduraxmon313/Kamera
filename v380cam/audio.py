"""
V380 audio kodeklari: kameradan kelgan ovozni PCM16 (8 kHz mono) ga aylantirish
va mikrofon ovozini kamera karnayi uchun IMA ADPCM blokiga kodlash.
Formatlar cimplesid/v380-mac (MIT) dan.
"""

import struct

STEP = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97,
    107, 118, 130, 143, 157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
    876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871,
    5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623,
    27086, 29794, 32767,
]
INDEX = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]
SAMPLE_RATE = 8000
TALK_BLOCK = 505          # 505 namuna -> 256 baytli ADPCM blok (~63 ms)


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


class _Ima:
    def __init__(self):
        self.pred = 0
        self.index = 0

    def nib(self, code):
        step = STEP[self.index]
        diff = step >> 3
        if code & 4:
            diff += step
        if code & 2:
            diff += step >> 1
        if code & 1:
            diff += step >> 2
        self.pred = _clamp(self.pred - diff if code & 8 else self.pred + diff, -32768, 32767)
        self.index = _clamp(self.index + INDEX[code], 0, 88)
        return self.pred


class AudioDecoder:
    """Kamera audio kadrini PCM16 LE baytlariga aylantiradi."""

    def __init__(self):
        self._ws = _Ima()
        self._aac = None            # PyAV AAC dekoder konteksti (birinchi AAC kadrida yaratiladi)
        self._aac_res = None        # 8 kHz mono s16 ga keltiruvchi resampler

    def decode(self, codec: str, data: bytes) -> bytes:
        if codec == "aac":
            return self._decode_aac(data)
        if codec == "alaw":
            return b"".join(struct.pack("<h", _alaw(b)) for b in data)
        if codec == "mulaw":
            return b"".join(struct.pack("<h", _ulaw(b)) for b in data)
        if codec == "pcm16":
            return data[: len(data) // 2 * 2]
        if codec == "ima_ws":            # yuqori nibble birinchi, holat kadrlar orasida saqlanadi
            out = []
            for b in data:
                out.append(self._ws.nib(b >> 4))
                out.append(self._ws.nib(b & 0x0F))
            return struct.pack(f"<{len(out)}h", *out)
        if codec == "ima_block":         # 4 bayt sarlavha, keyin past nibble birinchi
            if len(data) < 4:
                return b""
            st = _Ima()
            st.pred = struct.unpack_from("<h", data, 0)[0]
            st.index = _clamp(data[2], 0, 88)
            out = [st.pred]
            for b in data[4:]:
                out.append(st.nib(b & 0x0F))
                out.append(st.nib(b >> 4))
            return struct.pack(f"<{len(out)}h", *out)
        return b""

    def _decode_aac(self, data: bytes) -> bytes:
        """AAC (ADTS) kadrni PCM16 8 kHz mono baytlariga aylantiradi (PyAV orqali)."""
        if not data:
            return b""
        try:
            import av
        except ImportError:
            return b""
        if self._aac is None:
            self._aac = av.CodecContext.create("aac", "r")
            self._aac_res = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        out = bytearray()
        try:
            for pkt in self._aac.parse(data):
                for frame in self._aac.decode(pkt):
                    for rf in self._aac_res.resample(frame):
                        out += rf.to_ndarray().astype("<i2").tobytes()
        except Exception:
            return bytes(out)
        return bytes(out)


class ImaBlockEncoder:
    """Mikrofon -> kamera: 505 namuna -> 256 bayt (v380-mac IMAADPCMEncoder)."""

    def __init__(self):
        self.index = 0

    def encode(self, samples) -> bytes:
        out = bytearray(4 + (len(samples) - 1 + 1) // 2)
        struct.pack_into("<h", out, 0, samples[0])
        out[2] = self.index
        pred = samples[0]
        for i in range(1, len(samples)):
            step = STEP[self.index]
            diff = samples[i] - pred
            code = 0
            if diff < 0:
                code, diff = 8, -diff
            delta = step >> 3
            if diff >= step:
                code |= 4
                diff -= step
                delta += step
            if diff >= step >> 1:
                code |= 2
                diff -= step >> 1
                delta += step >> 1
            if diff >= step >> 2:
                code |= 1
                delta += step >> 2
            pred = _clamp(pred - delta if code & 8 else pred + delta, -32768, 32767)
            self.index = _clamp(self.index + INDEX[code], 0, 88)
            j = 4 + (i - 1) // 2
            if i % 2 == 1:
                out[j] = code
            else:
                out[j] |= code << 4
        return bytes(out)


def _alaw(a):
    a ^= 0x55
    t = (a & 0x0F) << 4
    seg = (a & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t = (t + 0x108) << (seg - 1)
    return t if a & 0x80 else -t


def _ulaw(u):
    u = ~u & 0xFF
    t = ((u & 0x0F) << 3) + 0x84
    t <<= (u & 0x70) >> 4
    return (0x84 - t) if u & 0x80 else (t - 0x84)

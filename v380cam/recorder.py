"""
Videoni qayta kodlamasdan (sifat yo'qotmasdan, CPU sarflamasdan) MP4 ga yozish.

Avval xom Annex-B oqim (.h264/.h265) yoziladi, so'ng PyAV bilan MP4 konteynerga
"remux" qilinadi. FPS haqiqiy kelgan kadrlar soni / vaqt bo'yicha hisoblanadi.
Upstream'dagi mp4_muxer.py faqat H.265 ni biladi - bu yerda codec farqi yo'q.
"""

import logging
import os
import time
from fractions import Fraction
from typing import Optional

import av

from .codec import detect_codec
from .session import MediaFrame as VideoFrame

log = logging.getLogger("v380.recorder")


class RawRecorder:
    def __init__(self, path_base: str):
        self.path_base = path_base
        self._f = None
        self.codec: Optional[str] = None
        self.frames = 0
        self.t_first = self.t_last = None
        self.ts_first = self.ts_last = 0      # kamera vaqt belgilari (ms), bo'lsa FPS shundan

    @property
    def raw_path(self):
        return f"{self.path_base}.{ {'hevc': 'h265'}.get(self.codec, 'h264') }"

    def write(self, f: VideoFrame) -> None:
        if self._f is None:
            if not f.is_key:
                return            # video kalit kadrdan boshlanishi shart
            self.codec = detect_codec(f.data) or "h264"
            os.makedirs(os.path.dirname(self.path_base) or ".", exist_ok=True)
            self._f = open(self.raw_path, "wb")
            self.t_first = time.monotonic()
        self._f.write(f.data)
        self.frames += 1
        self.t_last = time.monotonic()
        ts = getattr(f, "ts", 0)
        if ts:
            self.ts_first = self.ts_first or ts
            self.ts_last = ts

    @property
    def fps(self) -> float:
        if self.frames > 1 and self.ts_last > self.ts_first:
            return max(1.0, min(60.0, (self.frames - 1) * 1000 / (self.ts_last - self.ts_first)))
        if not self.t_first or self.frames < 2 or self.t_last <= self.t_first:
            return 15.0
        return max(1.0, min(60.0, (self.frames - 1) / (self.t_last - self.t_first)))

    def finish(self, keep_raw: bool = False) -> Optional[str]:
        if self._f is None:
            log.error("yozuvda birorta ham kalit kadr yo'q")
            return None
        self._f.close()
        mp4 = self.path_base + ".mp4"
        remux_to_mp4(self.raw_path, mp4, self.codec, self.fps)
        if not keep_raw:
            os.remove(self.raw_path)
        return mp4


def remux_to_mp4(raw_path: str, mp4_path: str, codec: str, fps: float) -> None:
    fps_frac = Fraction(round(fps * 1000), 1000).limit_denominator(1001)
    with av.open(raw_path, format=codec, options={"framerate": f"{fps:.3f}"}) as src, \
            av.open(mp4_path, "w", format="mp4") as dst:
        vin = src.streams.video[0]
        vout = dst.add_stream_from_template(vin)
        if codec == "hevc":
            vout.codec_tag = "hvc1"   # Windows/macOS pleerlari uchun
        tb = Fraction(1, 90000)
        step = 90000 / float(fps_frac)
        n = 0
        for pkt in src.demux(vin):
            if pkt.size == 0:
                continue
            # pts paket time_base'ida beriladi; PyAV uni MP4 oqimi time_base'iga o'tkazadi
            pkt.time_base = tb
            pkt.pts = pkt.dts = round(n * step)
            pkt.duration = round(step)
            pkt.stream = vout
            dst.mux(pkt)
            n += 1
    log.info("MP4: %s (%d kadr, %.2f fps)", mp4_path, n, fps)

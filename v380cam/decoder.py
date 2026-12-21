"""PyAV (FFmpeg) orqali kadrlarni dekodlash: H.264 va H.265 avtomatik."""

import logging
from typing import List, Optional

import av
import numpy as np

from .codec import detect_codec
from .session import MediaFrame as VideoFrame

log = logging.getLogger("v380.decoder")


class FrameDecoder:
    def __init__(self, codec: Optional[str] = None):
        self.codec = codec          # None = birinchi kalit kadrdan aniqlanadi
        self._ctx = None
        self.errors = 0

    def _open(self, codec: str):
        ctx = av.CodecContext.create(codec, "r")
        ctx.flags |= getattr(av.codec.context.Flags, "low_delay", 0)   # kechikishni kamaytirish
        ctx.thread_count = 2
        self._ctx = ctx
        self.codec = codec
        log.info("dekoder: %s", codec)

    def decode(self, f: VideoFrame) -> List[np.ndarray]:
        """Kadrni BGR (OpenCV formati) rasm(lar)ga aylantiradi."""
        return [fr.to_ndarray(format="bgr24") for fr in self.decode_frames(f)]

    def decode_frames(self, f: VideoFrame):
        """BGR ga o'tkazmasdan: kuzatuvchi kerakli kadrni kichraytirib oladi."""
        if self._ctx is None:
            if not f.is_key:
                return []
            codec = self.codec or detect_codec(f.data)
            if not codec:
                log.warning("codec aniqlanmadi, kalit kadr o'tkazib yuborildi")
                return []
            self._open(codec)
        try:
            return self._ctx.decode(av.Packet(f.data))
        except av.error.FFmpegError as e:
            self.errors += 1
            if self.errors <= 5 or self.errors % 100 == 0:
                log.warning("dekodlash xatosi #%d: %s", self.errors, e)
            return []

    def reset(self):
        self._ctx = None

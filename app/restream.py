"""Kamera oqimini Frigate (yoki boshqa NVR) uchun HTTP MPEG-TS sifatida tarqatish.

Frigate V380 bulut protokolini bilmaydi, faqat RTSP/HTTP oqimni o'qiydi. Bu yerda
kameradan kelgan H.264/H.265 kadrlar QAYTA KODLANMAYDI: ular kamera vaqt belgilari bilan
MPEG-TS konteyneriga solinadi va /frigate/stream.ts orqali beriladi (CPU deyarli sarflanmaydi).

Kirish FRIGATE_TOKEN bilan himoyalangan; Railway'da Frigate bu manzilni ichki tarmoq
(kamera.railway.internal) orqali o'qiydi, shuning uchun internetga trafik chiqmaydi.
"""

import asyncio
import hmac
import io
import logging
from fractions import Fraction

import av
from aiohttp import web

from v380cam.codec import detect_codec

log = logging.getLogger("restream")
_TB = Fraction(1, 1000)


class _Sink(io.RawIOBase):
    def __init__(self):
        self.buf = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.buf += b
        return len(b)

    def take(self) -> bytes:
        out, self.buf = bytes(self.buf), bytearray()
        return out


class TsMuxer:
    """Annex-B kadrlarni MPEG-TS baytlariga aylantiradi (qayta kodlamasdan)."""

    def __init__(self):
        self._sink = _Sink()
        self._out = None
        self._vs = None
        self._base = None
        self._last = -1
        self.frames = 0

    def feed(self, f) -> bytes:
        if self._out is None:
            if not f.is_key:
                return b""
            codec = detect_codec(f.data) or "h264"
            self._out = av.open(self._sink, "w", format="mpegts")
            self._vs = self._out.add_stream(codec, rate=15)
        ts = int(getattr(f, "ts", 0) or 0)
        if self._base is None:
            self._base = ts
        rel = ts - self._base
        if rel <= self._last or rel - self._last > 10_000:   # vaqt orqaga ketdi/sakradi -> taxminiy qadam
            rel = self._last + 66
        self._last = rel
        p = av.Packet(f.data)
        p.stream = self._vs
        p.time_base = _TB
        p.pts = p.dts = rel
        p.is_keyframe = bool(f.is_key)
        self._out.mux(p)
        self.frames += 1
        return self._sink.take()

    def close(self):
        try:
            if self._out is not None:
                self._out.close()
        except Exception:
            pass


def add_routes(app: web.Application, settings, hub):
    token = (getattr(settings, "frigate_token", None) or "").strip()

    async def stream(request: web.Request):
        if not token or not hmac.compare_digest(request.query.get("token", ""), token):
            raise web.HTTPForbidden(text="token noto'g'ri")
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=900)          # ~1 daqiqa kadr
        st = {"wait_key": True, "drops": 0}

        def put(f):
            if st["wait_key"] and not f.is_key:
                return
            if q.full():                                         # o'quvchi ortda qoldi -> kalit kadrdan davom
                while not q.empty():
                    q.get_nowait()
                st["drops"] += 1
                if not f.is_key:
                    st["wait_key"] = True
                    return
            st["wait_key"] = False
            q.put_nowait(f)

        def on_frame(f):
            loop.call_soon_threadsafe(put, f)

        resp = web.StreamResponse(headers={"Content-Type": "video/mp2t", "Cache-Control": "no-store"})
        await resp.prepare(request)
        log.info("Frigate oqimga ulandi (%s)", request.remote)
        hub.acquire()
        hub.add_video_listener(on_frame)
        mux = TsMuxer()
        try:
            while True:
                try:
                    f = await asyncio.wait_for(q.get(), 30)
                except asyncio.TimeoutError:
                    continue                                     # kamera qayta ulanmoqda — kutamiz
                data = await asyncio.to_thread(mux.feed, f)
                if data:
                    await resp.write(data)
        except (ConnectionResetError, asyncio.CancelledError, RuntimeError):
            pass
        finally:
            hub.remove_video_listener(on_frame)
            hub.release()
            mux.close()
            log.info("Frigate oqimdan uzildi (%d kadr, %d marta ortda qoldi)", mux.frames, st["drops"])
        return resp

    app.router.add_get("/frigate/stream.ts", stream)

"""
SD-karta: yozuvlar ro'yxati, mini app'da ijro (1x-32x, istalgan joydan), MP4 klip.

Vaqt: kamera mahalliy vaqtni "UTC go'yo" saqlaydi, shuning uchun soniyalar to'g'ridan-to'g'ri
UTC sifatida formatlanadi - vaqt zonasi o'zgartirilmaydi.
"""

import logging
import os
import tempfile
import threading
import time
from datetime import date
from typing import Callable, List, Optional

import cv2

from v380cam.audio import AudioDecoder
from v380cam.decoder import FrameDecoder
from v380cam.recorder import RawRecorder
from v380cam.session import Recording, V380Session

log = logging.getLogger("sd")


class SDService:
    def __init__(self, hub):
        self.hub = hub
        self._sess: Optional[V380Session] = None
        self._sess_at = 0.0
        self._lock = threading.Lock()

    def session(self, fresh=False) -> V380Session:
        with self._lock:
            if fresh or self._sess is None or time.monotonic() - self._sess_at > 600:
                self._sess = self.hub.new_session()
                self._sess_at = time.monotonic()
            return self._sess

    def _retry(self, fn):
        try:
            return fn(self.session())
        except Exception as e:
            log.info("SD so'rovi qayta urinilmoqda (%s)", e)
            return fn(self.session(fresh=True))

    def list_day(self, d: date) -> List[Recording]:
        return self._retry(lambda s: s.list_recordings(d.year, d.month, d.day))

    def player(self, rec: Recording, at: int, speed: float, on_jpeg, on_pcm, on_pos, on_end) -> "Player":
        return Player(self, rec, at, speed, on_jpeg, on_pcm, on_pos, on_end)

    def clip(self, rec: Recording, at: int, seconds: int) -> Optional[str]:
        """Yozuvdan [at, at+seconds] qismini MP4 qilib saqlaydi (qayta kodlamasdan)."""
        at = max(rec.start, min(at, rec.end - 1))
        end_ts = (at + seconds) * 1000
        pb = self._retry(lambda s: s.open_playback(rec, at))
        out = RawRecorder(os.path.join(tempfile.gettempdir(), f"sd_{rec.id}_{at}"))
        first_ts = None
        try:
            for f in pb.frames():
                if f.kind != "video":
                    continue
                if first_ts is None:
                    if not f.is_key:
                        continue
                    first_ts = f.ts
                if f.ts >= end_ts:
                    break
                out.write(f)
        finally:
            pb.close()
        if not out.frames:
            return None
        return out.finish()


class Player:
    """Bitta SD ijrosi: alohida thread, kamera vaqt belgilari bo'yicha tezlik."""

    def __init__(self, svc: SDService, rec: Recording, at: int, speed: float,
                 on_jpeg: Callable[[bytes], None], on_pcm: Callable[[bytes], None],
                 on_pos: Callable[[int], None], on_end: Callable[[str], None]):
        self.svc, self.rec = svc, rec
        self.at = max(rec.start, min(at, rec.end - 1))
        self.speed = speed
        self.on_jpeg, self.on_pcm, self.on_pos, self.on_end = on_jpeg, on_pcm, on_pos, on_end
        self._stop = threading.Event()
        self._pb = None
        threading.Thread(target=self._run, name="sd-play", daemon=True).start()

    def set_speed(self, speed: float):
        self.speed = speed
        self._anchor = None          # vaqt bog'lanishini qayta boshlash

    def stop(self):
        self._stop.set()
        pb = self._pb
        if pb:
            pb.close()

    def _run(self):
        s = self.svc.hub.s
        dec, adec = FrameDecoder(), AudioDecoder()
        min_dt = 1.0 / max(s.max_fps, 0.5)
        last_jpeg = 0.0
        self._anchor = None
        reason = "end"
        try:
            self._pb = self.svc._retry(lambda ss: ss.open_playback(self.rec, self.at))
            for f in self._pb.frames(self._stop.is_set):
                if self._stop.is_set():
                    reason = "stopped"
                    break
                if f.kind == "audio":
                    if self.speed == 1:
                        pcm = adec.decode(f.codec, f.data)
                        if pcm:
                            self.on_pcm(pcm)
                    continue
                if self.speed >= 16 and not f.is_key:
                    continue                     # tez ko'rish: faqat kalit kadrlar
                if self._anchor is None:
                    self._anchor = (time.monotonic(), f.ts)
                t0, ts0 = self._anchor
                wait = t0 + (f.ts - ts0) / 1000 / self.speed - time.monotonic()
                if wait > 0:
                    if self._stop.wait(min(wait, 2.0)):
                        reason = "stopped"
                        break
                imgs = dec.decode(f)
                now = time.monotonic()
                if not imgs or now - last_jpeg < min_dt:
                    continue
                img = imgs[-1]
                h, w = img.shape[:2]
                if w > s.max_width:
                    img = cv2.resize(img, (s.max_width, int(h * s.max_width / w)), interpolation=cv2.INTER_AREA)
                ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, s.jpeg_quality])
                if ok:
                    last_jpeg = now
                    self.on_jpeg(buf.tobytes())
                    self.on_pos(f.ts // 1000)
            else:
                reason = "end"
        except Exception as e:
            if not self._stop.is_set():
                log.warning("SD ijro xatosi: %s", e)
                reason = f"xato: {e}"
            else:
                reason = "stopped"
        finally:
            if self._pb:
                self._pb.close()
            self.on_end(reason)

"""
CameraHub: bitta kamera ulanishini ko'p tomoshabinlar o'rtasida bo'lishadi.

* on_demand rejimi: kimdir mini app'ni ochsa yoki rasm/video so'rasa ulanadi,
  IDLE_STOP_SEC davomida hech kim bo'lmasa uziladi -> SIM-karta trafigi tejaladi.
* always rejimi: 24/7 ulangan (keyingi bosqich - odamni aniqlash uchun kerak).
* Har bir kadr dekodlanadi (P-kadrlar uchun shart), JPEG esa MAX_FPS chastotada.
"""

import asyncio
import logging
import os
import tempfile
import threading
import time
from typing import Callable, List, Optional

import cv2

from v380cam.audio import TALK_BLOCK, AudioDecoder
from v380cam.decoder import FrameDecoder
from v380cam.recorder import RawRecorder
from v380cam.session import MediaFrame as VideoFrame
from v380cam.session import V380Session
from v380cam.source import CamConfig, CameraStream

log = logging.getLogger("hub")


class CameraHub:
    def __init__(self, settings):
        self.s = settings
        self._fake = None
        self._stream: Optional[CameraStream] = None
        self._worker: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self._users = 0                  # faol tomoshabinlar/so'rovlar
        self._last_use = time.monotonic()
        self._jpeg: Optional[bytes] = None
        self._jpeg_seq = 0
        self._jpeg_at = 0.0
        self._cond = threading.Condition()
        self._taps: List[Callable[[VideoFrame], None]] = []
        self.size = None
        self.fps_in = 0.0
        self._audio_listeners: List[Callable[[bytes], None]] = []
        self._video_listeners: List[Callable[[VideoFrame], None]] = []   # xom H.264 (WebCodecs tomoshabinlar)
        self.door_monitor = False
        self.door_frame = None  # faqat oxirgi (vaqt, av.VideoFrame), navbat yig'ilmaydi
        self._jpeg_consumers = 0            # MJPEG tomoshabinlar + kutilayotgan snapshotlar soni
        self._adec = AudioDecoder()
        self._talk_lock = threading.Lock()
        self._sess: Optional[V380Session] = None
        self._sess_lock = threading.Lock()
        self._talk = None
        self._talk_buf = []

    # ---- kamera sozlamasi ------------------------------------------------------
    def cam_config(self) -> CamConfig:
        if self.s.fake_camera:
            from tests.fake_v380 import FakeV380
            with self._lock:
                if self._fake is None:
                    self._fake = FakeV380(codec=self.s.fake_camera).start()
            return self._fake.cam_config()
        return self.s.camera

    def session(self, fresh: bool = False, bad: Optional[V380Session] = None) -> V380Session:
        """Barcha ishlar (jonli, SD, gaplashish) uchun BITTA login.

        V380 kamerasi bir vaqtda faqat bitta login (ticket) ni ushlaydi: yangi login oldingisining
        jonli oqimini jim qoldiradi. Shuning uchun hamma shu umumiy sessiyadan foydalanadi.
        fresh=True — qayta login (faqat `bad` hali joriy sessiya bo'lsa; boshqasi allaqachon
        yangilagan bo'lsa, o'shani qaytaradi — login "ping-pong"i bo'lmasin)."""
        with self._sess_lock:
            if fresh and self._sess is not None and (bad is None or bad is self._sess):
                self._sess = None
            if self._sess is None:
                self._sess = self.cam_config().session().connect()
            return self._sess

    def new_session(self) -> V380Session:            # eski nom (mos kelish uchun)
        return self.session()

    def _live_session(self, prev: Optional[V380Session]) -> V380Session:
        """Jonli oqim uchun: birinchi ulanishda mavjud sessiya, qayta ulanishda yangi login."""
        return self.session(fresh=prev is not None, bad=prev)

    # ---- hayot sikli ------------------------------------------------------------
    def _ensure_running(self):
        with self._lock:
            if self._stream is not None:
                return
        cfg = self.cam_config()
        with self._lock:
            if self._stream is not None:
                return
            self._stream = CameraStream(cfg, watchdog_sec=self.s.watchdog_sec,
                                        on_audio=self._on_audio,
                                        session_provider=self._live_session).start()
            self._worker = threading.Thread(target=self._decode_loop, args=(self._stream,),
                                            name="hub-decode", daemon=True)
            self._worker.start()
            log.info("kamera oqimi yoqildi")

    def _shutdown_stream(self):
        with self._lock:
            st, self._stream = self._stream, None
        if st:
            st.stop()
            log.info("kamera oqimi o'chirildi (tomoshabin yo'q)")
        with self._cond:
            self._jpeg = None

    def acquire(self):
        self._users += 1
        self._last_use = time.monotonic()
        self._ensure_running()

    def release(self):
        self._users = max(0, self._users - 1)
        self._last_use = time.monotonic()

    async def idle_watcher(self):
        if self.s.stream_mode == "always":
            self._ensure_running()
        while True:
            await asyncio.sleep(5)
            if (self.s.stream_mode == "on_demand" and self._stream is not None
                    and self._users == 0
                    and time.monotonic() - self._last_use > self.s.idle_stop_sec):
                await asyncio.to_thread(self._shutdown_stream)

    def close(self):
        self.talk_stop()
        self._shutdown_stream()
        if self._fake:
            self._fake.stop()

    # ---- dekodlash ----------------------------------------------------------------
    def _decode_loop(self, stream: CameraStream):
        dec = FrameDecoder()
        min_dt = 1.0 / max(self.s.max_fps, 0.5)
        n, t0 = 0, time.monotonic()
        while self._stream is stream:
            f = stream.get(0.5)
            if f is None:
                continue
            for tap in list(self._taps):
                try:
                    tap(f)
                except Exception:
                    log.exception("tap xatosi")
            if self._video_listeners:                       # xom H.264 -> WebCodecs tomoshabinlar
                for cb in list(self._video_listeners):
                    try:
                        cb(f)
                    except Exception:
                        log.exception("video tap xatosi")
            want_jpeg = self._jpeg_consumers > 0
            if not want_jpeg and self._jpeg is not None:
                with self._cond:
                    self._jpeg = None
            if not want_jpeg and not self.door_monitor:
                if dec._ctx is not None:
                    dec.reset()
                continue
            frames = dec.decode_frames(f)
            if not frames:
                continue
            if self.door_monitor:
                self.door_frame = (time.time(), frames[-1])
            if not want_jpeg:
                continue
            n += 1
            if time.monotonic() - t0 >= 2:
                self.fps_in = n / (time.monotonic() - t0)
                n, t0 = 0, time.monotonic()
            now = time.monotonic()
            if now - self._jpeg_at < min_dt:
                continue
            img = frames[-1].to_ndarray(format="bgr24")
            h, w = img.shape[:2]
            self.size = (w, h)
            if w > self.s.max_width:
                img = cv2.resize(img, (self.s.max_width, int(h * self.s.max_width / w)),
                                 interpolation=cv2.INTER_AREA)
            ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, self.s.jpeg_quality])
            if ok:
                with self._cond:
                    self._jpeg = buf.tobytes()
                    self._jpeg_seq += 1
                    self._jpeg_at = now
                    self._cond.notify_all()

    # ---- iste'molchilar uchun API --------------------------------------------------
    def wait_jpeg(self, after_seq: int, timeout: float = 5.0):
        """(seq, jpeg) yoki (after_seq, None). Thread ichida chaqiriladi."""
        with self._cond:
            self._cond.wait_for(lambda: self._jpeg is not None and self._jpeg_seq != after_seq,
                                timeout=timeout)
            if self._jpeg is not None and self._jpeg_seq != after_seq:
                return self._jpeg_seq, self._jpeg
            return after_seq, None

    async def snapshot(self, timeout: float = 45.0) -> Optional[bytes]:
        self.acquire()
        self.jpeg_acquire()
        try:
            deadline = time.monotonic() + timeout
            seq = -1
            while time.monotonic() < deadline:
                seq, jpg = await asyncio.to_thread(self.wait_jpeg, seq, 2.0)
                if jpg:
                    return jpg
            return None
        finally:
            self.jpeg_release()
            self.release()

    async def record_clip(self, seconds: int) -> Optional[str]:
        """MP4 klip yozadi (qayta kodlamasdan). Fayl yo'lini qaytaradi."""
        seconds = max(3, min(seconds, self.s.clip_max_sec))
        base = os.path.join(tempfile.gettempdir(), f"clip_{int(time.time())}")
        rec = RawRecorder(base)
        started = threading.Event()

        def tap(f: VideoFrame):
            rec.write(f)
            if rec.frames:
                started.set()

        self.acquire()
        self._taps.append(tap)
        try:
            ok = await asyncio.to_thread(started.wait, 45)
            if not ok:
                return None
            await asyncio.sleep(seconds)
        finally:
            self._taps.remove(tap)
            self.release()
        return await asyncio.to_thread(rec.finish)

    # ---- ovoz (kameradan) ---------------------------------------------------------
    def _on_audio(self, f: VideoFrame):
        if not self._audio_listeners:
            return
        pcm = self._adec.decode(f.codec, f.data)
        if pcm:
            for cb in list(self._audio_listeners):
                cb(pcm)

    # ---- xom H.264 video (WebCodecs) va JPEG iste'molchi hisobi -------------------
    def add_video_listener(self, cb):
        self._video_listeners.append(cb)

    def remove_video_listener(self, cb):
        if cb in self._video_listeners:
            self._video_listeners.remove(cb)

    def jpeg_acquire(self):
        self._jpeg_consumers += 1

    def jpeg_release(self):
        self._jpeg_consumers = max(0, self._jpeg_consumers - 1)

    def add_audio_listener(self, cb):
        self._audio_listeners.append(cb)

    def remove_audio_listener(self, cb):
        if cb in self._audio_listeners:
            self._audio_listeners.remove(cb)

    # ---- boshqaruv -----------------------------------------------------------------
    def ptz(self, direction: Optional[str]):
        st = self._stream
        if st is None or not st.stats.connected:
            raise RuntimeError("jonli oqim ulanmagan")
        st.ptz(direction)
        dw = getattr(self, "doorwatch", None)
        if direction is None and dw is not None:            # burish tugadi — eshik joyini qayta topamiz
            dw.ptz_moved()

    def light(self, mode: str):
        st = self._stream
        if st is None or not st.stats.connected:
            raise RuntimeError("jonli oqim ulanmagan")
        st.set_light(mode)

    # ---- gaplashish (mikrofon -> kamera) -------------------------------------------
    def talk_start(self):
        with self._talk_lock:
            if self._talk is None:
                try:
                    self._talk = self.session().open_talk()
                except Exception:
                    self._talk = self.session(fresh=True).open_talk()
                self._talk_buf = []
                log.info("gaplashish boshlandi")

    def talk_feed(self, pcm16: bytes):
        """8 kHz mono int16 LE. 505 namunalik bloklarga yig'ib yuboradi."""
        import struct
        with self._talk_lock:
            if self._talk is None:
                return
            self._talk_buf.extend(struct.unpack(f"<{len(pcm16) // 2}h", pcm16[: len(pcm16) // 2 * 2]))
            while len(self._talk_buf) >= TALK_BLOCK:
                blk, self._talk_buf = self._talk_buf[:TALK_BLOCK], self._talk_buf[TALK_BLOCK:]
                try:
                    self._talk.send_block(blk)
                except OSError:
                    self._talk.close()
                    self._talk = None
                    raise

    def talk_stop(self):
        with self._talk_lock:
            if self._talk is not None:
                self._talk.close()
                self._talk = None
                log.info("gaplashish tugadi")

    def status(self) -> dict:
        st = self._stream.stats if self._stream else None
        return {
            "mode": self.s.stream_mode,
            "running": self._stream is not None,
            "connected": bool(st and st.connected),
            "viewers": self._users,
            "codec": st.codec if st else None,
            "size": self.size,
            "fps": round(self.fps_in, 1),
            "traffic_mb": round(st.bytes_rx / 1048576, 1) if st else 0,
            "reconnects": st.reconnects if st else 0,
            "last_error": st.last_error if st else "",
            "fake": bool(self.s.fake_camera),
            "relay": st.relay if st else "",
            "audio_frames": st.audio_frames if st else 0,
            "talking": self._talk is not None,
        }

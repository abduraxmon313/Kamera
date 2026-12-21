"""
24/7 ishlaydigan kamera oqimi: avtomatik qayta ulanish, watchdog, statistika.

    stream = CameraStream(cfg)
    stream.start()
    for frame in stream.frames():   # VideoFrame (Annex-B)
        ...
    stream.stop()
"""

import logging
import queue
import random
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .cloud import KEEPALIVE, AuthError, CloudConfig, V380Cloud
from .codec import detect_codec
from .protocol import PacketParser, VideoFrame

log = logging.getLogger("v380.source")


@dataclass
class Stats:
    started: float = field(default_factory=time.time)
    bytes_rx: int = 0                 # tarmoqdan olingan jami bayt (trafik)
    frames: int = 0
    key_frames: int = 0
    dropped_frames: int = 0
    connects: int = 0
    reconnects: int = 0
    last_error: str = ""
    connected: bool = False
    codec: Optional[str] = None
    connect_time_s: Optional[float] = None   # register+login+oqim ochish
    first_frame_s: Optional[float] = None    # ulanishdan birinchi kadrgacha
    first_key_s: Optional[float] = None      # ulanishdan birinchi kalit kadrgacha
    last_frame_at: float = 0.0
    outage_log: List[tuple] = field(default_factory=list)   # (uzilish_boshi, tiklangan, soniya)


class CameraStream:
    def __init__(self, cfg: CloudConfig, watchdog_sec: float = 20.0,
                 max_backoff: float = 60.0, queue_size: int = 120,
                 on_raw: Optional[Callable[[bytes], None]] = None):
        self.cloud = V380Cloud(cfg)
        self.watchdog_sec = watchdog_sec
        self.max_backoff = max_backoff
        self.stats = Stats()
        self.on_raw = on_raw
        self._q: "queue.Queue[VideoFrame]" = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()
        self._wait_key = False
        self._down_since: Optional[float] = None

    # ---- ommaviy API --------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="v380-stream", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._close_sock()
        if self._thread:
            self._thread.join(timeout=5)

    def get(self, timeout: float = 1.0) -> Optional[VideoFrame]:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def frames(self):
        while not self._stop.is_set():
            f = self.get(0.5)
            if f is not None:
                yield f

    def force_reconnect(self):
        """Test uchun: joriy ulanishni uzib, qayta ulanishni majburlash."""
        log.warning("qo'lda uzildi (test)")
        self._close_sock()

    # ---- ichki ---------------------------------------------------------------
    def _close_sock(self):
        with self._lock:
            s, self._sock = self._sock, None
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def _run(self):
        backoff = 2.0
        self._down_since = None
        while not self._stop.is_set():
            t0 = time.monotonic()
            auth_failed = False
            try:
                self._session(t0)
            except AuthError as e:
                auth_failed = True
                self.stats.last_error = str(e)
                log.error("%s - parol/ID ni tekshiring.", e)
            except Exception as e:   # tarmoq, timeout, protokol
                if self._stop.is_set():
                    break
                self.stats.last_error = f"{type(e).__name__}: {e}"
                log.warning("ulanish uzildi: %s", self.stats.last_error)
            finally:
                self._close_sock()
                if self.stats.connected or self._down_since is None:
                    self._down_since = time.time()
                self.stats.connected = False
            if self._stop.is_set():
                break
            if time.monotonic() - t0 > 120:     # uzoq barqaror ishlagan - boshidan
                backoff = 2.0
            # parol xato bo'lsa bulutni zo'riqtirmaymiz: 5 daqiqa kutamiz
            wait = 300.0 if auth_failed else backoff * random.uniform(0.8, 1.2)
            log.info("%.1f s dan keyin qayta ulanadi", wait)
            self._stop.wait(wait)
            backoff = min(backoff * 2, self.max_backoff)
        log.info("oqim to'xtatildi")

    def _session(self, t0: float):
        st = self.stats
        try:
            self.cloud.register()
        except Exception as e:
            log.info("register muvaffaqiyatsiz (%s), davom etiladi", e)
        sess = self.cloud.login()
        sock = self.cloud.open_stream(sess)
        sock.settimeout(5.0)
        with self._lock:
            self._sock = sock
        connected_at = time.monotonic()
        if st.connects:
            st.reconnects += 1
            ds = self._down_since
            if ds:
                st.outage_log.append((ds, time.time(), round(time.time() - ds, 1)))
        self._down_since = None
        self._wait_key = True      # yangi ulanish: birinchi kalit kadrdan boshlaymiz
        st.connects += 1
        st.connected = True
        st.connect_time_s = round(connected_at - t0, 3)
        log.info("ulandi (%.2f s)", st.connect_time_s)

        parser = PacketParser(sess.cipher)
        got_first = got_key = False
        dropped_seen = 0
        last_ka = last_video = time.monotonic()
        while not self._stop.is_set():
            try:
                data = sock.recv(65536)
                if not data:
                    raise ConnectionError("server oqimni yopdi")
                st.bytes_rx += len(data)
                if self.on_raw:
                    self.on_raw(data)
                for f in parser.feed(data):
                    now = time.monotonic()
                    last_video = now
                    st.frames += 1
                    st.last_frame_at = time.time()
                    if not got_first:
                        got_first = True
                        st.first_frame_s = round(now - connected_at, 3)
                    if f.is_key:
                        st.key_frames += 1
                        if not got_key:
                            got_key = True
                            st.first_key_s = round(now - connected_at, 3)
                            st.codec = detect_codec(f.data) or st.codec
                    self._put(f)
                st.dropped_frames += parser.dropped_frames - dropped_seen
                dropped_seen = parser.dropped_frames
            except socket.timeout:
                pass
            now = time.monotonic()
            if now - last_ka >= 5.0:          # upstream'da bu har recv'da yuborilardi
                sock.sendall(KEEPALIVE)
                last_ka = now
            if now - last_video > self.watchdog_sec:
                raise TimeoutError(f"{self.watchdog_sec:.0f} s davomida video kelmadi")

    def _put(self, f: VideoFrame):
        # Iste'molchi sekin bo'lsa kechikish to'planmasin: navbatni tozalab, keyingi
        # kalit kadrgacha P-kadrlarni tashlaymiz (aks holda dekoder buziladi).
        if self._wait_key:
            if not f.is_key:
                return
            self._wait_key = False
        try:
            self._q.put_nowait(f)
        except queue.Full:
            with self._q.mutex:
                self._q.queue.clear()
            self.stats.dropped_frames += 1
            if f.is_key:
                self._q.put_nowait(f)
            else:
                self._wait_key = True

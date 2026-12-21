"""
24/7 ishlaydigan jonli oqim: avtomatik qayta ulanish, watchdog, statistika,
PTZ/chiroq boshqaruvi, ovoz.
"""

import logging
import queue
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional

from .codec import detect_codec
from .session import CredentialError, MediaFrame, V380Session

log = logging.getLogger("v380.source")


@dataclass
class CamConfig:
    device_id: int
    password: str = field(repr=False)
    username: str = "admin"
    port: int = 8800
    relay: str = ""           # bo'sh = dispatch orqali avtomatik
    hd: bool = True

    def session(self) -> V380Session:
        return V380Session(self.device_id, self.password, self.username, self.port, self.relay, self.hd)


@dataclass
class Stats:
    bytes_rx: int = 0
    frames: int = 0
    key_frames: int = 0
    audio_frames: int = 0
    dropped_frames: int = 0
    connects: int = 0
    reconnects: int = 0
    last_error: str = ""
    connected: bool = False
    codec: Optional[str] = None
    relay: str = ""
    connect_time_s: Optional[float] = None
    first_key_s: Optional[float] = None
    last_frame_at: float = 0.0
    outage_log: List[tuple] = field(default_factory=list)


class CameraStream:
    def __init__(self, cfg: CamConfig, watchdog_sec: float = 20.0, max_backoff: float = 60.0,
                 queue_size: int = 120, on_audio: Optional[Callable[[MediaFrame], None]] = None,
                 session_provider: Optional[Callable[[Optional[V380Session]], V380Session]] = None):
        self.cfg = cfg
        self.watchdog_sec = watchdog_sec
        self.max_backoff = max_backoff
        self.stats = Stats()
        self.on_audio = on_audio
        self.session_provider = session_provider      # umumiy login (hub): SD/gaplashish bilan bitta ticket
        self.session: Optional[V380Session] = None
        self._sock = None
        self._q: "queue.Queue[MediaFrame]" = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._wait_key = False
        self._down_since: Optional[float] = None
        self._last_video = 0.0
        self._wd_msg = ""

    # ---- ommaviy API --------------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, name="v380-live", daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        self._close()
        if self._thread:
            self._thread.join(timeout=5)

    def get(self, timeout: float = 1.0) -> Optional[MediaFrame]:
        try:
            return self._q.get(timeout=timeout)
        except queue.Empty:
            return None

    def force_reconnect(self):
        self._close()

    def ptz(self, direction: Optional[str]):
        if self.session:
            self.session.ptz(direction)

    def set_light(self, mode: str):
        if self.session:
            self.session.set_light(mode)

    # ---- ichki --------------------------------------------------------------------
    def _close(self):
        s, self._sock = self._sock, None
        if s:
            s.close()

    def _run(self):
        backoff = 2.0
        while not self._stop.is_set():
            t0 = time.monotonic()
            cred = False
            try:
                self._session(t0)
            except CredentialError as e:
                cred = True
                self.stats.last_error = str(e)
                log.error("%s", e)
            except Exception as e:
                if self._stop.is_set():
                    break
                self.stats.last_error = self._wd_msg or f"{type(e).__name__}: {e}"
                log.warning("ulanish uzildi: %s", self.stats.last_error)
            finally:
                self._close()
                if self.stats.connected or self._down_since is None:
                    self._down_since = time.time()
                self.stats.connected = False
            if self._stop.is_set():
                break
            if time.monotonic() - t0 > 120:
                backoff = 2.0
            wait = 300.0 if cred else backoff * random.uniform(0.8, 1.2)
            log.info("%.1f s dan keyin qayta ulanadi", wait)
            self._stop.wait(wait)
            backoff = min(backoff * 2, self.max_backoff)

    def _session(self, t0: float):
        st = self.stats
        sess = self.session_provider(self.session) if self.session_provider else self.cfg.session().connect()
        sock = sess.start_live()
        self.session, self._sock = sess, sock
        if self._stop.is_set():
            return
        if st.connects:
            st.reconnects += 1
            if self._down_since:
                st.outage_log.append((self._down_since, time.time(), round(time.time() - self._down_since, 1)))
        self._down_since = None
        self._wait_key = True
        self._wd_msg = ""
        st.connects += 1
        st.connected = True
        st.relay = sess.relay
        st.connect_time_s = round(time.monotonic() - t0, 3)
        log.info("jonli oqim ochildi (%.2f s, relay %s)", st.connect_time_s, sess.relay)
        connected_at = time.monotonic()
        self._last_video = connected_at
        got_key = [False]

        # watchdog: video kelmasa soketni yopadi -> read_live istisno beradi
        def watchdog():
            while self._sock is sock and not self._stop.is_set():
                if time.monotonic() - self._last_video > self.watchdog_sec:
                    self._wd_msg = f"{self.watchdog_sec:.0f} s davomida video kelmadi"
                    sock.close()
                    return
                time.sleep(1)

        threading.Thread(target=watchdog, daemon=True).start()

        def on_frame(f: MediaFrame):
            st.bytes_rx += len(f.data)
            if f.kind == "audio":
                st.audio_frames += 1
                if self.on_audio:
                    self.on_audio(f)
                return
            now = time.monotonic()
            self._last_video = now
            st.frames += 1
            st.last_frame_at = time.time()
            if f.is_key:
                st.key_frames += 1
                if not got_key[0]:
                    got_key[0] = True
                    st.first_key_s = round(now - connected_at, 3)
                    st.codec = detect_codec(f.data) or st.codec
            self._put(f)

        sess.read_live(sock, on_frame, self._stop.is_set)

    def _put(self, f: MediaFrame):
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

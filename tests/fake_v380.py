"""
Soxta V380 bulut serveri - kamerasiz to'liq test uchun.

Haqiqiy protokolni (upstream tahliliga ko'ra) taqlid qiladi: register, JSON-RPC
login (parolni tekshiradi), oqim handshake, 64/80 AES bilan shifrlangan video.
Video jonli kodlanadi (H.264 yoki H.265), kadrda kompyuter soati chiziladi -
xuddi kamera OSD'si kabi. Uzilishlarni simulyatsiya qilish mumkin:
    drop()       - joriy ulanishlarni uzish (4G uzildi)
    outage(sec)  - N soniya ulanishlarni qabul qilmaslik (internet yo'q)
    stall(sec)   - ulanish ochiq, lekin video kelmaydi (watchdog testi)
"""

import base64
import json
import secrets
import socket
import struct
import threading
import time
from datetime import datetime
from fractions import Fraction

import av
import cv2
import numpy as np
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from v380cam.crypto import _V380_KEY, encrypt_64_80, new_cipher
from v380cam.protocol import build_packets


class FakeV380:
    def __init__(self, device_id=12345678, password="test-pass", codec="h264",
                 width=640, height=360, fps=15, gop=30, host="127.0.0.1"):
        self.device_id, self.password = device_id, password
        self.codec, self.w, self.h, self.fps, self.gop = codec, width, height, fps, gop
        self.host = host
        self.handle = secrets.randbelow(2**31)
        self.session = secrets.randbelow(2**31)
        self._stop = threading.Event()
        self._refuse_until = 0.0
        self._stall_until = 0.0
        self._conns = set()
        self._lock = threading.Lock()
        self.logins = 0
        self.stream_sessions = 0
        self.keepalives = 0
        self._servers = {}
        for name in ("register", "api", "stream"):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, 0))
            s.listen(8)
            s.settimeout(0.5)
            self._servers[name] = s
        self.ports = {k: v.getsockname()[1] for k, v in self._servers.items()}

    # -- boshqaruv ---------------------------------------------------------------
    def start(self):
        for name, s in self._servers.items():
            threading.Thread(target=self._accept, args=(name, s), daemon=True).start()
        return self

    def stop(self):
        self._stop.set()
        self.drop()
        for s in self._servers.values():
            s.close()

    def drop(self):
        with self._lock:
            conns = list(self._conns)
        for c in conns:
            try:
                c.shutdown(socket.SHUT_RDWR)
                c.close()
            except OSError:
                pass

    def outage(self, sec):
        self._refuse_until = time.time() + sec
        self.drop()

    def stall(self, sec):
        self._stall_until = time.time() + sec

    def cloud_config(self, password=None):
        from v380cam.cloud import CloudConfig
        return CloudConfig(device_id=self.device_id,
                           password=self.password if password is None else password,
                           server=self.host, api_port=self.ports["api"],
                           register_port=self.ports["register"],
                           stream_port=self.ports["stream"], timeout=5)

    # -- ichki ---------------------------------------------------------------------
    def _accept(self, name, srv):
        while not self._stop.is_set():
            try:
                c, _ = srv.accept()
            except (socket.timeout, OSError):
                continue
            if time.time() < self._refuse_until:
                c.close()           # "internet yo'q"
                continue
            with self._lock:
                self._conns.add(c)
            threading.Thread(target=self._handle, args=(name, c), daemon=True).start()

    def _handle(self, name, c):
        try:
            c.settimeout(5)
            getattr(self, f"_h_{name}")(c)
        except (OSError, ValueError):
            pass
        finally:
            with self._lock:
                self._conns.discard(c)
            try:
                c.close()
            except OSError:
                pass

    @staticmethod
    def _recv(c, n):
        b = bytearray()
        while len(b) < n:
            x = c.recv(n - len(b))
            if not x:
                raise OSError("closed")
            b += x
        return bytes(b)

    def _h_register(self, c):
        self._recv(c, 64)
        c.sendall(struct.pack("<II", 0xAC, 1).ljust(32, b"\0"))

    def _h_api(self, c):
        hdr = self._recv(c, 8)
        req = json.loads(self._recv(c, struct.unpack_from("<H", hdr, 4)[0]))
        p = req["params"]
        l2 = AES.new(p["randomKey"].encode(), AES.MODE_ECB).decrypt(base64.b64decode(p["password"]))
        l1 = AES.new(_V380_KEY, AES.MODE_ECB).decrypt(unpad(l2, 16))
        ok = p["deviceId"] == self.device_id and unpad(l1, 16).decode() == self.password
        if ok:
            self.logins += 1
            resp = {"id": req["id"], "result": {"code": 0},
                    "v380": {"session": self.session, "handle": self.handle,
                             "pri": {"audio": 0, "battery": 100}}}
        else:
            resp = {"id": req["id"], "result": {"code": -1, "msg": "password error"}}
        body = json.dumps(resp).encode()
        # haqiqiy server ham JSON oldidan binar sarlavha yuboradi; ikki bo'lakda jo'natamiz
        c.sendall(b"\x00\x03\x00\xfe" + struct.pack("<H", len(body)) + b"\0\0" + body[:20])
        time.sleep(0.05)
        c.sendall(body[20:])

    def _h_stream(self, c):
        req = self._recv(c, 256)
        dev, handle, sess = struct.unpack_from("<III", req, 62)
        ok = dev == self.device_id and handle == self.handle
        c.sendall(b"\x91\x01" + b"\0" * 6 + struct.pack("<i", 4 if ok else -1) + b"\0" * 4)
        if not ok:
            return
        self._recv(c, 256)          # init
        self.stream_sessions += 1
        c.setblocking(False)
        cipher = new_cipher(self.handle)
        enc = self._encoder()
        t_next, n = time.monotonic(), 0
        while not self._stop.is_set():
            try:
                while True:
                    d = c.recv(4096)
                    if not d:
                        return
                    self.keepalives += d.count(b"\x01\x21\x00\x00")
            except BlockingIOError:
                pass
            if time.time() < self._stall_until:
                time.sleep(0.1)
                continue
            for pkt in enc.encode(self._picture(n)):
                data = bytes(pkt)
                is_key = bool(pkt.is_keyframe)
                if is_key or len(data) >= 64:
                    data = encrypt_64_80(data, cipher)
                meta = struct.pack("<QI", int(time.time() * 1000), n).ljust(16, b"\0")
                self._sendall_nb(c, build_packets(data, is_key, meta))
            n += 1
            t_next += 1 / self.fps
            time.sleep(max(0, t_next - time.monotonic()))

    @staticmethod
    def _sendall_nb(c, data):
        view = memoryview(data)
        while view:
            try:
                k = c.send(view)
                view = view[k:]
            except BlockingIOError:
                time.sleep(0.005)

    def _encoder(self):
        name = {"h264": "libx264", "hevc": "libx265"}[self.codec]
        enc = av.CodecContext.create(name, "w")
        enc.width, enc.height, enc.pix_fmt = self.w, self.h, "yuv420p"
        enc.time_base = Fraction(1, self.fps)
        enc.framerate = Fraction(self.fps, 1)
        enc.gop_size = self.gop
        enc.max_b_frames = 0
        opts = {"preset": "ultrafast", "tune": "zerolatency"}
        if self.codec == "hevc":
            opts["x265-params"] = f"keyint={self.gop}:log-level=error:repeat-headers=1"
        enc.options = opts
        return enc

    def _picture(self, n):
        img = np.full((self.h, self.w, 3), 40, np.uint8)
        x = int((n * 7) % (self.w - 80))
        cv2.rectangle(img, (x, 120), (x + 80, 220), (0, 200, 255), -1)
        cv2.putText(img, datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3], (10, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        cv2.putText(img, f"FAKE V380 #{n}", (10, self.h - 20),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2)
        fr = av.VideoFrame.from_ndarray(img, format="bgr24").reformat(format="yuv420p")
        fr.pts = n
        return fr


if __name__ == "__main__":
    srv = FakeV380().start()
    print("Soxta V380 server:", srv.ports, "device", srv.device_id, "parol", srv.password)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()

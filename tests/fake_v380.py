"""
Soxta V380 bulut (dispatch + relay) - kamerasiz to'liq test uchun.

v380-mac protokolini taqlid qiladi: 1167 login (faqat "deviceId" foydalanuvchi va
pkcs7 parol qabul qilinadi - mijoz variantlarni sinashi tekshiriladi), 301/303
jonli video + IMA ADPCM ovoz, PTZ/chiroq buyruqlarini yozib boradi, 361/362
SD ro'yxat, 363/364 SD ijro (200 paketlik oyna, ack), 377 gaplashish.
Simulyatsiya: drop(), outage(sec), stall(sec).
"""

import hashlib
import json
import math
import os
import secrets
import socket
import struct
import threading
import time
from datetime import datetime, timezone
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import av
import cv2
import numpy as np

from v380cam.audio import AudioDecoder, ImaBlockEncoder, TALK_BLOCK
from v380cam.session import _ecb, encrypt_password, encrypt_video, media_key

DEVICE_VERSION = 32      # >30 => media shifrlangan


class FakeV380:
    def __init__(self, device_id=12345678, password="test-pass", codec="h264",
                 width=640, height=360, fps=15, gop=30, host="127.0.0.1"):
        self.device_id, self.password = device_id, password
        self.codec, self.w, self.h, self.fps, self.gop = codec, width, height, fps, gop
        self.host = host
        self.ticket = secrets.randbelow(2**31)
        self.session = secrets.randbelow(2**31)
        self.key = media_key(self.ticket)
        self._stop = threading.Event()
        self._refuse_until = self._stall_until = 0.0
        self._conns, self._lock = set(), threading.Lock()
        self.logins = self.live_sessions = 0
        self._vid = threading.local()                       # har oqimga alohida o'quvchi (VideoCapture thread-safe emas)
        # Haqiqiy V380 kabi: yangi login oldingi ticket'ni bekor qiladi (eski jonli oqim jim qoladi)
        self.single_login = os.environ.get("FAKE_SINGLE_LOGIN") == "1"
        self.pan, self.pan_dir = [0.0, 0.0], (0, 0)        # PTZ: kadr shu piksel qadar suriladi (sinov)
        self._vid_path = os.environ.get("FAKE_VIDEO")       # haqiqiy video (sinov): aylanib qaytadi
        if os.environ.get("FAKE_SIZE"):                      # masalan 1280x720
            self.w, self.h = (int(x) for x in os.environ["FAKE_SIZE"].lower().split("x"))
        self.login_variants = []
        self.controls = []            # (turi, baytlar)
        self.talk_pcm = bytearray()   # kamera "karnayi"ga kelgan ovoz
        self.dispatch_calls = 0
        # kun davomida 3 ta yozuv (soat 08:00, 12:30, 18:45; 40 s)
        self.rec_len = 40

        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind((host, 0))
        self.srv.listen(16)
        self.srv.settimeout(0.5)
        self.port = self.srv.getsockname()[1]

        fake = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                sign = hashlib.sha1(f"dev_id={req['dev_id']}&platform={req['platform']}"
                                    f"&timestamp={req['timestamp']}hsdata2022".encode()).hexdigest()
                fake.dispatch_calls += 1
                ok = sign == req["sign"] and req["dev_id"] == fake.device_id
                body = json.dumps({"code": 2000 if ok else 4001,
                                   "data": [{"ip": "127.0.0.9"}, {"ip": fake.host}] if ok else []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer((host, 0), H)
        self.dispatch_url = f"http://{host}:{self.http.server_address[1]}/api/v1/get_stream_server"

    # ---------------------------------------------------------------- boshqaruv
    def start(self):
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        import v380cam.session as S
        S.DISPATCH_URL = self.dispatch_url
        S.V380Session._hints.clear()
        return self

    def stop(self):
        self._stop.set()
        self.drop()
        self.srv.close()
        self.http.shutdown()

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

    def cam_config(self, password=None):
        from v380cam.source import CamConfig
        return CamConfig(device_id=self.device_id,
                         password=self.password if password is None else password,
                         port=self.port)

    def recordings_for(self, y, m, d):
        base = int(datetime(y, m, d, tzinfo=timezone.utc).timestamp())
        out = []
        for i, (hh, mm, typ) in enumerate(((8, 0, 1), (12, 30, 2), (18, 45, 3)), 1):
            st = base + hh * 3600 + mm * 60
            out.append((d * 100 + i, typ, st, st + self.rec_len))
        return out

    # ---------------------------------------------------------------- tarmoq
    def _accept(self):
        while not self._stop.is_set():
            try:
                c, _ = self.srv.accept()
            except (socket.timeout, OSError):
                continue
            if time.time() < self._refuse_until:
                c.close()
                continue
            with self._lock:
                self._conns.add(c)
            threading.Thread(target=self._handle, args=(c,), daemon=True).start()

    def _handle(self, c):
        try:
            c.settimeout(10)
            head = self._recv(c, 4)
            cmd = struct.unpack("<I", head)[0]
            fn = {1167: self._login, 301: self._live, 361: self._list, 363: self._playback,
                  377: self._talk}.get(cmd)
            if fn:
                fn(c, head)
        except (OSError, ValueError, struct.error):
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

    # ---------------------------------------------------------------- login
    def _login(self, c, head):
        p = head + self._recv(c, 516)
        version = p[8]
        dev = struct.unpack_from("<I", p, 13)[0]
        user = p[71:103].split(b"\0")[0].decode()
        rnd = p[103:119]
        self.login_variants.append((version, user))
        if version != 31:
            c.sendall(struct.pack("<i", -100).ljust(32, b"\0"))
            return
        if dev != self.device_id:
            code = 1018
        elif user != str(self.device_id):
            code = 1011                                    # yangi firmware: ID foydalanuvchi
        else:
            import v380cam.session as S
            orig = S.secrets.choice
            it = iter(rnd)
            S.secrets.choice = lambda _a: next(it)
            try:
                expect = encrypt_password(self.password, "pkcs7")
            finally:
                S.secrets.choice = orig
            code = 1001 if p[103:103 + len(expect)] == expect else 1012
        r = bytearray(256)
        struct.pack_into("<II", r, 0, 1168, code)
        if code == 1001:
            self.logins += 1
            if self.single_login:
                self.ticket = secrets.randbelow(2**31)
                self.key = media_key(self.ticket)
            r[12] = DEVICE_VERSION
            struct.pack_into("<II", r, 13, self.ticket, self.session)
            r[21], r[22] = 5, 1
        c.sendall(bytes(r))

    def _check_ticket(self, p):
        return struct.unpack_from("<II", p, 62) == (self.device_id, self.ticket)

    # ---------------------------------------------------------------- jonli
    def _live(self, c, head):
        p = head + self._recv(c, 252)
        if not self._check_ticket(p):
            c.sendall(struct.pack("<Ii", 401, -11).ljust(32, b"\0"))
            return
        c.sendall(struct.pack("<Ii", 401, 0).ljust(32, b"\0"))
        self._recv(c, 256)                     # 303
        self.live_sessions += 1
        my_ticket, key = self.ticket, self.key
        c.setblocking(False)
        enc, aenc = self._encoder(), ImaBlockEncoder()
        t_next, n, ctl = time.monotonic(), 0, bytearray()
        while not self._stop.is_set():
            try:
                while True:
                    d = c.recv(4096)
                    if not d:
                        return
                    ctl += d
            except BlockingIOError:
                pass
            while len(ctl) >= 16:
                b, ctl = bytes(ctl[:16]), ctl[16:]
                if b[0] == 0xAA:
                    xy = struct.unpack_from("<HH", b, 8)
                    self.controls.append(("ptz", xy))
                    self.pan_dir = ({1001: -1, 1002: 1}.get(xy[0], 0), {1003: -1, 1004: 1}.get(xy[1], 0))
                elif b[0] == 0xC4:
                    self.controls.append(("light", {0xE9: "on", 0xEA: "off", 0xEB: "auto"}.get(b[4])))
            if time.time() < self._stall_until or (self.single_login and self.ticket != my_ticket):
                time.sleep(0.1)                # boshqa login bo'ldi -> bu oqim endi kadr olmaydi
                continue
            ts = int(time.time() * 1000)
            for pkt in enc.encode(self._picture(n, datetime.now())):
                data = encrypt_video(key, bytes(pkt))
                meta = struct.pack("<6xHQ", self.fps, ts)
                self._send_nb(c, self._live_packets(0x00 if pkt.is_keyframe else 0x01, meta + data))
            # ~66 ms ovoz: 440 Hz ohang, 1 ta ADPCM blok
            tone = [int(8000 * math.sin(2 * math.pi * 440 * (n * TALK_BLOCK + i) / 8000)) for i in range(TALK_BLOCK)]
            blk = aenc.encode(tone)
            body = struct.pack("<6xHQ", 0, ts) + _ecb(key).encrypt(blk[:256]) + blk[256:]
            self._send_nb(c, self._live_packets(0x16, body))
            n += 1
            t_next += 1 / self.fps
            time.sleep(max(0, t_next - time.monotonic()))

    @staticmethod
    def _live_packets(typ, body, chunk=1400):
        pieces = [body[i:i + chunk] for i in range(0, len(body), chunk)]
        out = bytearray()
        for i, pc in enumerate(pieces):
            out += bytes([0x7F, typ, 0]) + struct.pack("<HHH", len(pieces), i, len(pc)) + b"\0\0\0" + pc
        return bytes(out)

    # ---------------------------------------------------------------- SD ro'yxat
    def _list(self, c, head):
        p = head + self._recv(c, 252)
        if not self._check_ticket(p):
            c.sendall(struct.pack("<ii", 461, -1).ljust(32, b"\0"))
            return
        y, m, d = struct.unpack_from("<3H", p, 72)
        c.sendall(struct.pack("<I", 2000).ljust(32, b"\0"))         # relay keepalive
        c.sendall(struct.pack("<iiH", 461, 1, 3).ljust(32, b"\0"))
        self._recv(c, 32)                                            # 362
        recs = self.recordings_for(y, m, d)
        blk = bytearray(512)
        struct.pack_into("<IHH", blk, 0, 462, 12, len(recs))
        for i, (rid, typ, st, en) in enumerate(recs):
            o = 8 + 13 * i
            struct.pack_into("<IBII", blk, o, rid, typ, st, en)
        c.sendall(bytes(blk))

    # ---------------------------------------------------------------- SD ijro
    def _playback(self, c, head):
        p = head + self._recv(c, 252)
        rid = struct.unpack_from("<I", p, 70)[0]
        y, mo, d, hh, mi, ss = struct.unpack_from("<HBBBBB", p, 74)
        rec = next((r for r in self.recordings_for(y, mo, d) if r[0] == rid), None)
        if not self._check_ticket(p) or rec is None:
            c.sendall(struct.pack("<Ii", 463, -1).ljust(64, b"\0"))
            return
        at = int(datetime(y, mo, d, hh, mi, ss, tzinfo=timezone.utc).timestamp())
        r = bytearray(64)
        struct.pack_into("<Ii", r, 0, 463, 1000)
        struct.pack_into("<hh", r, 14, self.w, self.h)
        c.sendall(bytes(r))
        self._recv(c, 32)                                            # 364 start
        enc = self._encoder()
        nframes = max(0, (rec[3] - at) * self.fps)
        pkt_no = 0
        for i in range(nframes):
            ts = (at * 1000) + int(i * 1000 / self.fps)
            when = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
            for pk in enc.encode(self._picture(i, when, label=f"SD #{rid}")):
                data = encrypt_video(self.key, bytes(pk))
                fr = struct.pack("<IH4xQI", i, 0 if pk.is_keyframe else 1, ts, len(data)) + data
                for k in range(0, len(fr), 32000):                   # paket uzunligi 16 bitli: katta kadr bo'laklanadi
                    part = fr[k:k + 32000]
                    c.sendall(struct.pack("<BBHHxx", 0x7F, 0, pkt_no & 0xFFFF, len(part)) + part)
                    pkt_no += 1
                    if pkt_no % 200 == 0:                            # oyna to'ldi: ack kutamiz
                        c.sendall(struct.pack("<BBHHxx", 0x6F, 0, 0, 0))
                        while True:
                            a = self._recv(c, 32)
                            if struct.unpack_from("<I", a, 0)[0] == 364 and a[4] == 2:
                                break
                            if a[4] == 3:
                                return
        c.sendall(struct.pack("<BBHHxx", 0xEF, 0, 0, 0))
        try:
            while c.recv(4096):        # mijoz yopguncha kutamiz (haqiqiy kamera kabi)
                pass
        except OSError:
            pass

    # ---------------------------------------------------------------- gaplashish
    def _talk(self, c, head):
        p = head + self._recv(c, 252)
        if not self._check_ticket(p):
            c.sendall(struct.pack("<ii", 477, -1).ljust(32, b"\0"))
            return
        c.sendall(struct.pack("<ii", 477, 1000).ljust(32, b"\0"))
        dec = AudioDecoder()
        while not self._stop.is_set():
            h = self._recv(c, 16)
            cmd = struct.unpack_from("<I", h, 0)[0]
            if cmd == 188:
                continue
            if cmd != 1013:
                return
            ln = struct.unpack_from("<H", h, 13)[0]
            body = self._recv(c, ln)
            n = len(body) // 16 * 16
            body = _ecb(self.key).decrypt(body[:n]) + body[n:]
            self.talk_pcm += dec.decode("ima_block", body)

    # ---------------------------------------------------------------- video
    @staticmethod
    def _send_nb(c, data):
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

    def _video_frame(self):
        cap = getattr(self._vid, "cap", None)
        if cap is None:
            cap = self._vid.cap = cv2.VideoCapture(self._vid_path)
        ok, img = cap.read()
        if not ok:
            cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, img = cap.read()
        return cv2.resize(img, (self.w, self.h)) if ok else None

    def _picture(self, n, when, label="FAKE V380 LIVE"):
        img = self._video_frame() if self._vid_path else None
        if img is not None and label.endswith("LIVE"):
            self.pan[0] += 4 * self.pan_dir[0]
            self.pan[1] += 4 * self.pan_dir[1]
            if self.pan != [0.0, 0.0]:                     # kamera burilgan: manzara teskari tomonga siljiydi
                M = np.float32([[1, 0, -self.pan[0]], [0, 1, -self.pan[1]]])
                img = cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), borderMode=cv2.BORDER_REFLECT)
        if img is None:
            img = np.full((self.h, self.w, 3), 40, np.uint8)
            x = int((n * 7) % (self.w - 80))
            cv2.rectangle(img, (x, 120), (x + 80, 220), (0, 200, 255), -1)
        cv2.putText(img, when.strftime("%Y-%m-%d %H:%M:%S"), (10, 40),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        cv2.putText(img, f"{label} #{n}", (10, self.h - 20), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (200, 200, 200), 2)
        fr = av.VideoFrame.from_ndarray(img, format="bgr24").reformat(format="yuv420p")
        fr.pts = n
        return fr


if __name__ == "__main__":
    srv = FakeV380().start()
    print("Soxta V380:", srv.port, srv.dispatch_url, "device", srv.device_id, "parol", srv.password)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        srv.stop()

"""
V380 relay protokoli (V380 Pro ilovasi ishlatadigan yo'l) - Python versiyasi.

Manba: cimplesid/v380-mac (MIT, 2026), u o'z navbatida PyanSofyan/V380Decoder
va prsyahmi/v380 ga asoslangan. Bu yerda faqat Swift'dan Python'ga ko'chirilgan.

Ulanish:
  1. dispatch (dispa1.av380.net) -> kamera hozir ulangan relay server IP'lari
  2. relay:8800 ga login (1167) -> ticket, session, media kalit
  3. har bir ish uchun alohida TCP: jonli video (301), SD ro'yxat (361),
     SD ijro (363), gaplashish (377). PTZ/chiroq - jonli video soketi orqali.
Faqat qurilma ID va QURILMA paroli kerak (V380 akkaunti emas).
"""

import hashlib
import json
import logging
import os
import secrets
import socket
import struct
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Callable, List, Optional

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

log = logging.getLogger("v380.session")

DISPATCH_URL = os.environ.get("V380_DISPATCH_URL", "http://dispa1.av380.net:8001/api/v1/get_stream_server")
STATIC_KEY = b"macrovideo+*#!^@"
_ALPHA = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


class V380Error(Exception):
    pass


class CredentialError(V380Error):
    """Noto'g'ri ID/parol - qayta urinish foyda bermaydi."""


class OfflineError(V380Error):
    pass


@dataclass
class MediaFrame:
    kind: str                 # "video" | "audio"
    data: bytes               # video: Annex-B; audio: kodek baytlari
    is_key: bool = False
    ts: int = 0               # kamera vaqt belgisi (ms)
    codec: str = ""           # audio: alaw | ima_ws | ima_block | pcm16 ...


@dataclass
class Recording:
    id: int
    type: int                 # 1 oddiy, 2 harakat, 3 signal
    start: int                # kamera mahalliy vaqti, "UTC go'yo" sekundlarda
    end: int

    def to_dict(self):
        return {"id": self.id, "type": self.type, "start": self.start, "end": self.end}


# ---------------------------------------------------------------------------- yordamchi
def _put(buf: bytearray, off: int, fmt: str, *v):
    struct.pack_into(fmt, buf, off, *v)


def _ascii(buf: bytearray, off: int, s: str, maxlen: int):
    b = s.encode()[:maxlen]
    buf[off:off + len(b)] = b


def _ecb(key: bytes):
    return AES.new(key, AES.MODE_ECB)


def _decrypt_blocks(key: bytes, data: bytes) -> bytes:
    n = len(data) // 16 * 16
    return _ecb(key).decrypt(data[:n]) + data[n:] if n else data


def decrypt_video(key: bytes, data: bytes) -> bytes:
    """Har 80 baytning birinchi 64 tasi shifrlangan."""
    c = _ecb(key)
    out = bytearray(data)
    off = 0
    while off + 64 <= len(out):
        out[off:off + 64] = c.decrypt(bytes(out[off:off + 64]))
        off += 80
    return bytes(out)


def encrypt_video(key: bytes, data: bytes) -> bytes:   # testlar uchun
    c = _ecb(key)
    out = bytearray(data)
    off = 0
    while off + 64 <= len(out):
        out[off:off + 64] = c.encrypt(bytes(out[off:off + 64]))
        off += 80
    return bytes(out)


def find_start_code(p: bytes) -> Optional[int]:
    for i in range(0, min(16, len(p) - 3)):
        if p[i] == 0 and p[i + 1] == 0 and p[i + 2] == 1:
            return i - 1 if i > 0 and p[i - 1] == 0 else i
    return None


def media_key(ticket: int) -> bytes:
    return struct.pack("<IQI", ticket & 0xFFFFFFFF, 0x618123462C14795C, 0x82800DF0)


def encrypt_password(pw: str, encoding: str) -> bytes:
    rnd = bytes(secrets.choice(_ALPHA) for _ in range(16))
    pwb = pw.encode()
    if encoding == "zero48":
        block = pwb[:48].ljust(48, b"\0")
        block = _ecb(rnd).encrypt(_ecb(STATIC_KEY).encrypt(block))
        return rnd + block
    once = _ecb(STATIC_KEY).encrypt(pad(pwb, 16))
    return rnd + _ecb(rnd).encrypt(pad(once, 16))[:64]


def dispatch(device_id: int, platform: int = 10001, timeout: float = 10) -> List[str]:
    """V380 dispatch serveridan kamera ulangan relay IP'larini so'rash."""
    ts = int(time.time())
    sign = hashlib.sha1(f"dev_id={device_id}&platform={platform}&timestamp={ts}hsdata2022".encode()).hexdigest()
    body = json.dumps({"dev_id": device_id, "platform": platform, "timestamp": ts, "sign": sign}).encode()
    req = urllib.request.Request(DISPATCH_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        resp = json.loads(r.read())
    if resp.get("code") != 2000 or not resp.get("data"):
        raise V380Error(f"dispatch javobi: code={resp.get('code')}")
    return [s["ip"] for s in resp["data"] if s.get("ip")]


class Sock:
    def __init__(self, host: str, port: int, timeout: float = 8):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.settimeout(timeout)
        try:                                   # 4G dan to'p-to'p keladigan kadrlar uchun katta bufer
            self.s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 2 << 20)
            self.s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.wlock = threading.Lock()

    def write(self, b: bytes):
        with self.wlock:
            self.s.sendall(b)

    def read_exact(self, n: int, timeout: float = 10) -> bytes:
        self.s.settimeout(timeout)
        buf = bytearray()
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("relay ulanishni yopdi")
            buf += chunk
        return bytes(buf)

    def read_some(self, n: int, timeout: float) -> bytes:
        self.s.settimeout(timeout)
        d = self.s.recv(n)
        if not d:
            raise ConnectionError("relay ulanishni yopdi")
        return d

    def close(self):
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.s.close()


# ---------------------------------------------------------------------------- sessiya
class V380Session:
    """Bitta login (ticket) - jonli video, SD, gaplashish uchun umumiy."""

    _hints = {}     # device_id -> {"relay":..., "variant":...} (jarayon ichida eslab qolinadi)

    def __init__(self, device_id: int, password: str, username: str = "admin",
                 port: int = 8800, relay: str = "", hd: bool = True):
        self.device_id = device_id
        self.password = password
        self.username = username
        self.port = port
        self.hd = hd
        self.fixed_relay = relay
        self.relay = ""
        self.ticket = 0
        self.session_id = 0
        self.device_version = 0
        self.key = b"\0" * 16
        self.info = {}
        self._live: Optional[Sock] = None

    @property
    def host(self) -> str:
        return f"{self.device_id}.nvdvr.net"

    @property
    def encrypted(self) -> bool:
        return self.device_version > 30

    # ------------------------------------------------------------ login
    def connect(self):
        """Relay topib login qiladi. Xato bo'lsa V380Error/CredentialError."""
        hint = self._hints.setdefault(self.device_id, {})
        candidates = []
        if self.fixed_relay:
            candidates.append(self.fixed_relay)
        else:
            if hint.get("relay"):
                candidates.append(hint["relay"])
            try:
                candidates += [ip for ip in dispatch(self.device_id) if ip not in candidates]
            except Exception as e:
                log.warning("dispatch xatosi: %s", e)
        if not candidates:
            raise V380Error("relay server topilmadi (dispatch javob bermadi)")
        last: Exception = V380Error("relay yo'q")
        for ip in candidates:
            self.relay = ip
            try:
                self._authenticate(hint)
                hint["relay"] = ip
                log.info("relay %s orqali login OK (deviceVersion=%d)", ip, self.device_version)
                return self
            except CredentialError:
                raise
            except Exception as e:
                last = e
                log.info("relay %s: %s", ip, e)
        raise last

    def _authenticate(self, hint):
        versions, users, pws = [31, 2], ["entered", "device"], ["zero48", "pkcs7"]
        rem = hint.get("variant")
        if rem:
            v, u, p = rem
            versions.sort(key=lambda x: x != v)
            users.sort(key=lambda x: x != u)
            pws.sort(key=lambda x: x != p)
        if self.username == str(self.device_id):
            users = ["entered"]
        last: Exception = CredentialError("user")
        for v in versions:
            other_version = False
            for u in users:
                for p in pws:
                    try:
                        self._login_once(v, u, p)
                        hint["variant"] = (v, u, p)
                        return
                    except CredentialError as e:
                        last = e
                        if e.args[0] == "user":
                            break                 # boshqa foydalanuvchi nomi
                        if e.args[0] == "password":
                            continue              # boshqa parol kodlash
                        raise                     # ID noto'g'ri
                    except OfflineError as e:
                        last = e
                        continue
                    except V380Error as e:        # sarlavha versiyasi mos emas
                        last = e
                        other_version = True
                        break
                if other_version:
                    break
                if isinstance(last, CredentialError) and last.args[0] == "password":
                    raise CredentialError("Kamera paroli noto'g'ri")
            if not isinstance(last, CredentialError):
                continue
            break
        if isinstance(last, CredentialError) and last.args[0] == "user":
            raise CredentialError("Kamera foydalanuvchi nomi qabul qilinmadi")
        raise last

    def _login_once(self, version, user_choice, pw_enc):
        s = Sock(self.relay, self.port, timeout=5)
        try:
            user = str(self.device_id) if user_choice == "device" else self.username
            pw = encrypt_password(self.password, pw_enc)
            cmd = bytearray(520)
            _put(cmd, 0, "<I", 1167)
            _put(cmd, 4, "<I", 1022)
            cmd[8] = version
            _put(cmd, 9, "<I", 1)
            _put(cmd, 13, "<I", self.device_id)
            _ascii(cmd, 17, self.host, 50)
            _put(cmd, 67, "<I", self.port)
            _ascii(cmd, 71, user, 32)
            cmd[103:103 + len(pw)] = pw
            s.write(bytes(cmd))
            resp = s.read_some(512, 8)
            t_end = time.monotonic() + 0.8
            while len(resp) < 256 and time.monotonic() < t_end:
                try:
                    resp += s.read_some(512 - len(resp), 0.3)
                except (socket.timeout, ConnectionError):
                    break
        finally:
            s.close()
        if len(resp) < 8:
            raise V380Error(f"qisqa login javobi ({len(resp)} bayt)")
        cmd_r, code = struct.unpack_from("<Ii", resp, 0)
        if cmd_r != 1168:
            raise V380Error(f"login rad etildi (kod {struct.unpack_from('<i', resp, 0)[0]})")
        if code == 1011:
            raise CredentialError("user")
        if code == 1012:
            raise CredentialError("password")
        if code == 1018:
            raise CredentialError("Kamera ID raqami noto'g'ri")
        if code == 1002:
            raise OfflineError("kamera oflayn yoki parol noto'g'ri (relay kodi 1002)")
        if code != 1001 or len(resp) < 23:
            raise V380Error(f"login xatosi (kod {code})")
        self.device_version = resp[12]
        self.ticket, self.session_id = struct.unpack_from("<II", resp, 13)
        self.key = media_key(self.ticket)
        self.info = {"device_version": resp[12], "device_type": resp[21], "cam_type": resp[22]}

    def _routed(self, cmd_id: int, client: int) -> bytearray:
        b = bytearray(256)
        _put(b, 0, "<II", cmd_id, client)
        _ascii(b, 8, self.host, 50)
        _put(b, 58, "<III", self.port, self.device_id, self.ticket)
        return b

    @staticmethod
    def _wait_reply(s: Sock, n: int) -> bytes:
        head = s.read_exact(n, 10)
        while struct.unpack_from("<I", head, 0)[0] == 2000:      # relay keepalive
            head = s.read_exact(n, 10)
        return head

    # ------------------------------------------------------------ jonli video
    def start_live(self) -> Sock:
        s = Sock(self.relay, self.port, timeout=8)
        try:
            cmd = self._routed(301, 1022)
            _put(cmd, 70, "<II", self.session_id, 1 if self.hd else 0)
            cmd[78] = 20
            _put(cmd, 79, "<I", 1)
            s.write(bytes(cmd))
            resp = s.read_some(412, 8)
            t_end = time.monotonic() + 0.6
            while len(resp) < 26 and time.monotonic() < t_end:
                try:
                    resp += s.read_some(412 - len(resp), 0.3)
                except socket.timeout:
                    break
            if len(resp) < 8 or struct.unpack_from("<I", resp, 0)[0] != 401:
                raise V380Error(f"jonli oqim javobi kutilmagan: {resp[:16].hex()}")
            result = struct.unpack_from("<i", resp, 4)[0]
            if result in (-11, -12):
                raise V380Error(f"kamera oqimni rad etdi ({result})")
            audio_bits = resp[23] if len(resp) > 23 else 0
            log.info("jonli oqim ochildi (javob %d bayt, audio biti=%d)", len(resp), audio_bits)
            start = bytearray(256)
            _put(start, 0, "<IH", 303, 0x3001)
            s.write(bytes(start))
        except Exception:
            s.close()
            raise
        self._live = s
        return s

    def read_live(self, s: Sock, on_frame: Callable[[MediaFrame], None], stop: Callable[[], bool]):
        """Kadrlarni o'qiydi. Ulanish uzilsa istisno ko'taradi."""
        video, vtotal = bytearray(), 0
        audio, atotal, next_a = bytearray(), 0, -1
        bad = 0
        seen_types = set()
        while not stop():
            b = s.read_exact(1, 15)
            if b[0] != 0x7F:
                continue
            h = b + s.read_exact(11, 15)
            typ = h[1]
            total, cur, ln = struct.unpack_from("<HHH", h, 3)
            if not (0 < ln <= 20000 and 0 < total and cur < total):
                continue
            chunk = s.read_exact(ln, 15)
            if typ not in seen_types:
                seen_types.add(typ)
                log.info("kadr turi %#x (uzunlik %d) — jami turlar: %s",
                         typ, ln, " ".join(f"{t:#x}" for t in sorted(seen_types)))
            if typ in (0x00, 0x01, 0x28, 0x29):
                if cur == 0 or total != vtotal:
                    video, vtotal = bytearray(), total
                video += chunk
                if cur != total - 1 or len(video) <= 16:
                    continue
                payload = bytes(video[16:])
                if self.encrypted:
                    payload = decrypt_video(self.key, payload)
                sc = find_start_code(payload)
                ts = struct.unpack_from("<Q", video, 8)[0]
                video = bytearray()
                if sc is None:
                    bad += 1
                    if bad in (1, 50):
                        log.warning("dekodlanmaydigan kadr (tur %#x)", typ)
                    if not self.hd and bad >= 15:
                        self.hd = True
                        raise V380Error("past sifatli oqim ochilmadi, HD ga o'tiladi")
                    continue
                bad = 0
                on_frame(MediaFrame("video", payload[sc:], typ in (0x00, 0x28), ts))
            elif typ == 0x1A:
                if cur == 0 or total != atotal:
                    audio, atotal = bytearray(), total
                audio += chunk
                if cur != total - 1 or len(audio) <= 16:
                    continue
                p = bytes(audio[16:])
                if self.encrypted:
                    p = _decrypt_blocks(self.key, p)
                on_frame(MediaFrame("audio", p, ts=struct.unpack_from("<Q", audio, 8)[0], codec="alaw"))
                audio = bytearray()
            elif typ == 0x16:
                if cur == 0:
                    audio, atotal, next_a = bytearray(), total, 0
                if total != atotal or cur != next_a:
                    audio, next_a = bytearray(), -1
                    continue
                audio += chunk
                next_a += 1
                if cur != total - 1:
                    continue
                full, audio, next_a = bytes(audio), bytearray(), -1
                if len(full) <= 20:
                    continue
                ts = struct.unpack_from("<Q", full, 8)[0]
                if self.encrypted and len(full) >= 48:
                    on_frame(MediaFrame("audio", _decrypt_blocks(self.key, full[16:]), ts=ts, codec="ima_block"))
                else:
                    on_frame(MediaFrame("audio", full[20:], ts=ts, codec="ima_ws"))
            elif typ == 0x18:                       # AAC ovoz (yangi proshivkalar, 8 kHz mono)
                if cur == 0 or total != atotal:
                    audio, atotal = bytearray(), total
                audio += chunk
                if cur != total - 1 or len(audio) <= 16:
                    continue
                ts = struct.unpack_from("<Q", audio, 8)[0]
                p = bytes(audio[16:])               # 16 baytlik metama'lumotni tashlab yuborish
                if self.encrypted:
                    p = _decrypt_blocks(self.key, p)
                on_frame(MediaFrame("audio", p, ts=ts, codec="aac"))
                audio = bytearray()

    # ------------------------------------------------------------ boshqaruv (jonli soket orqali)
    def _control(self, b: bytes):
        s = self._live
        if s is None:
            raise V380Error("jonli oqim ochiq emas")
        s.write(b)

    def set_light(self, mode: str):
        sub = {"on": 0xE9, "off": 0xEA, "auto": 0xEB}[mode]
        self._control(bytes([0xC4, 0, 0, 0, sub, 0x03, 0, 0, 0, 0x01, 0, 0, 0, 0, 0, 0]))

    def ptz(self, direction: Optional[str]):
        """direction: left/right/up/down yoki None (to'xtatish)."""
        x = {"left": 1001, "right": 1002}.get(direction, 1000)
        y = {"up": 1003, "down": 1004}.get(direction, 1000)
        b = bytearray(16)
        b[0] = 0xAA
        _put(b, 4, "<HHHH", 1000, 1000, x, y)
        b[14] = 1
        self._control(bytes(b))

    # ------------------------------------------------------------ SD-karta ro'yxati
    def list_recordings(self, year: int, month: int, day: int) -> List[Recording]:
        s = Sock(self.relay, self.port, timeout=8)
        try:
            cmd = self._routed(361, 1012)
            cmd[70] = 0
            cmd[71] = 0
            for base, hh, mm, ss in ((72, 0, 0, 0), (92, 23, 59, 59)):
                _put(cmd, base, "<6H", year, month, day, hh, mm, ss)
            s.write(bytes(cmd))
            head = self._wait_reply(s, 32)
            c, r = struct.unpack_from("<ii", head, 0)
            if not (c == 461 or r == 1) or r < 0:
                raise V380Error(f"SD qidiruv rad etildi ({c}/{r}). Kamerada SD-karta bormi?")
            ask = bytearray(32)
            _put(ask, 0, "<I", 362)
            s.write(bytes(ask))
            segs: List[Recording] = []
            while True:
                try:
                    blk = s.read_exact(512, 8)
                except socket.timeout:
                    break
                c = struct.unpack_from("<I", blk, 0)[0]
                if c == 460:
                    break
                if c != 462:
                    continue
                flag, n = struct.unpack_from("<HH", blk, 4)
                for i in range(min(n, (512 - 8) // 13)):
                    o = 8 + 13 * i
                    rid = struct.unpack_from("<i", blk, o)[0]
                    if rid > 0:
                        st, en = struct.unpack_from("<II", blk, o + 5)
                        segs.append(Recording(rid, blk[o + 4], st, en))
                if flag == 12:
                    break
            return sorted(segs, key=lambda r: r.start)
        finally:
            s.close()

    # ------------------------------------------------------------ SD-karta ijrosi
    def open_playback(self, rec: Recording, at: int) -> "Playback":
        return Playback(self, rec, at)

    # ------------------------------------------------------------ gaplashish
    def open_talk(self) -> "Talk":
        return Talk(self)


def _clock(seconds: int) -> bytes:
    t = time.gmtime(seconds)
    return struct.pack("<HBBBBB", t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec)


class Playback:
    """SD yozuvini ijro etish (363/364). Kamera 200 paketlik oyna bilan yuboradi."""

    def __init__(self, sess: V380Session, rec: Recording, at: int):
        self.sess, self.rec = sess, rec
        self.note = 0
        self.frame_id = 0
        self.packet = 0
        self.closed = False
        s = Sock(sess.relay, sess.port, timeout=8)
        try:
            req = sess._routed(363, 1012)
            _put(req, 70, "<I", rec.id)
            req[74:81] = _clock(at)
            s.write(bytes(req))
            resp = sess._wait_reply(s, 64)
            c, r = struct.unpack_from("<Ii", resp, 0)
            if c != 463 or r != 1000:
                raise V380Error(f"kamera ijroni rad etdi ({c}/{r})")
            self.width, self.height = struct.unpack_from("<hh", resp, 14)
            st = bytearray(32)
            _put(st, 0, "<I", 364)
            st[4], st[5] = 1, 0
            _put(st, 6, "<HII", 200, 0, rec.id)
            st[16:23] = _clock(at)
            s.write(bytes(st))
        except Exception:
            s.close()
            raise
        self.s = s

    def _ack(self):
        a = bytearray(32)
        _put(a, 0, "<I", 364)
        a[4], a[5] = 2, self.note
        _put(a, 6, "<HHxxI", 200, self.frame_id & 0xFFFF, self.rec.id)
        _put(a, 23, "<H", self.packet)
        try:
            self.s.write(bytes(a))
        except OSError:
            pass      # kamera allaqachon hammasini yuborib yopgan bo'lishi mumkin - buferdagini o'qiymiz

    def frames(self, stop: Callable[[], bool] = lambda: False):
        """MediaFrame generatori. Yozuv tugasa to'xtaydi."""
        pending = bytearray()
        since_ack = 0
        while not stop() and not self.closed:
            h = self.s.read_exact(8, 15)
            typ, note = h[0], h[1]
            packet, size = struct.unpack_from("<HH", h, 2)
            body = self.s.read_exact(size, 15) if size else b""
            if typ == 0x7F:
                self.note, self.packet = note, packet
                pending += body
                since_ack += 1
                yield from self._drain(pending)
                if since_ack >= 200:
                    self._ack()
                    since_ack = 0
            elif typ == 0x6F:
                self._ack()
                since_ack = 0
            elif typ == 0xEF:
                return
            elif typ == 0x1F:
                continue
            else:
                raise V380Error(f"ijro paketi turi {typ:#x}")

    def _drain(self, buf: bytearray):
        off = 0
        while len(buf) - off >= 22:
            fid, typ = struct.unpack_from("<IH", buf, off)
            ts = struct.unpack_from("<Q", buf, off + 10)[0]
            size = struct.unpack_from("<I", buf, off + 18)[0]
            if size > 0x80000:
                raise V380Error("yozuv kadri juda katta")
            if len(buf) - off < 22 + size:
                break
            body = bytes(buf[off + 22: off + 22 + size])
            off += 22 + size
            self.frame_id = fid
            if typ in (0, 1, 40, 41, 50, 51, 52, 53):
                if find_start_code(body) is None and self.sess.encrypted:
                    body = decrypt_video(self.sess.key, body)
                sc = find_start_code(body)
                if sc is None:
                    continue
                yield MediaFrame("video", body[sc:], typ in (0, 40, 50, 52), ts)
            elif typ in (21, 22):
                if self.sess.encrypted:
                    body = _decrypt_blocks(self.sess.key, body)
                codec = "pcm16" if typ == 21 else ("ima_block" if self.sess.encrypted else "ima_ws")
                yield MediaFrame("audio", body, ts=ts, codec=codec)
        del buf[:off]

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            st = bytearray(32)
            _put(st, 0, "<I", 364)
            st[4] = 3
            self.s.write(bytes(st))
        except OSError:
            pass
        self.s.close()


class Talk:
    """Mikrofon -> kamera karnayi (377/477, keyin 1013 paketlar)."""

    def __init__(self, sess: V380Session):
        from .audio import ImaBlockEncoder
        self.sess = sess
        self.enc = ImaBlockEncoder()
        self.frame_id = 0
        self.last_ka = time.monotonic()
        s = Sock(sess.relay, sess.port, timeout=8)
        try:
            cmd = sess._routed(377, 1002)
            _put(cmd, 70, "<II", sess.session_id, 1 if sess.hd else 0)
            s.write(bytes(cmd))
            head = sess._wait_reply(s, 32)
            c, r = struct.unpack_from("<ii", head, 0)
            if c != 477 or r != 1000:
                raise V380Error(f"kamera gaplashishni rad etdi ({c}/{r})")
        except Exception:
            s.close()
            raise
        self.s = s

    def send_block(self, samples) -> None:
        """505 ta int16 namuna (8 kHz)."""
        if time.monotonic() - self.last_ka >= 3:
            ka = bytearray(16)
            _put(ka, 0, "<I", 188)
            self.s.write(bytes(ka))
            self.last_ka = time.monotonic()
            self.s.s.setblocking(False)
            try:
                while self.s.s.recv(4096):
                    pass
            except (BlockingIOError, OSError):
                pass
            self.s.s.setblocking(True)
            self.s.s.settimeout(3)
        payload = self.enc.encode(samples)
        if self.sess.encrypted:
            n = len(payload) // 16 * 16
            payload = _ecb(self.sess.key).encrypt(payload[:n]) + payload[n:]
        chunks = [payload[i:i + 496] for i in range(0, len(payload), 496)]
        for i, body in enumerate(chunks):
            h = bytearray(16)
            _put(h, 0, "<I", 1013)
            h[4], h[5], h[6] = len(chunks), i, 0x16
            _put(h, 13, "<H", len(body))
            h[15] = self.frame_id & 0xFF
            self.s.write(bytes(h) + body)
        self.frame_id += 1

    def close(self):
        self.s.close()

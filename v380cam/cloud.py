"""
V380 bulut mijozi: ro'yxatdan o'tish, login, oqim soketini ochish.

Asos: j-bloggs/v380-4g-stream client.py (MIT). Tuzatishlar:
  * JSON-RPC javobi bitta recv() bilan emas, to'liq JSON kelguncha o'qiladi;
  * parol, AES kaliti va handle hech qachon logga yozilmaydi;
  * xatolar istisno (exception) sifatida qaytadi - qayta ulanish mantiqi uchun;
  * barcha soketlarda timeout bor.

Muhim: barcha ulanishlar KAMERADAN EMAS, kompyuterdan bulutga chiquvchi (outbound)
ulanishlar. Shuning uchun kamera 192.168.10.2 lokal manzilda bo'lsa ham, uy
kompyuteri yoki VPS'dan ishlaydi - port ochish kerak emas.
"""

import json
import logging
import secrets
import socket
import struct
import time
from dataclasses import dataclass, field

from .crypto import encrypt_password, new_cipher, random_key

log = logging.getLogger("v380.cloud")

DEFAULT_SERVER = "194.195.251.29"   # upstream standarti; hududga qarab boshqa bo'lishi mumkin


class V380Error(Exception):
    pass


class AuthError(V380Error):
    """Parol/ID noto'g'ri - qayta urinish foyda bermaydi."""


@dataclass
class CloudConfig:
    device_id: int
    password: str = field(repr=False)
    server: str = DEFAULT_SERVER
    api_port: int = 8089
    register_port: int = 8900
    stream_port: int = 8800
    timeout: float = 15.0


@dataclass
class Session:
    session: int
    handle: int
    info: dict
    cipher: object = field(repr=False)


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise V380Error("server ulanishni yopdi")
        buf += chunk
    return bytes(buf)


def _extract_json(text: str):
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start:i + 1])
    return None


class V380Cloud:
    def __init__(self, cfg: CloudConfig):
        self.cfg = cfg

    @property
    def domain(self) -> str:
        return f"{self.cfg.device_id}.nvdvr.net"

    def _connect(self, port):
        s = socket.create_connection((self.cfg.server, port), timeout=self.cfg.timeout)
        s.settimeout(self.cfg.timeout)
        return s

    # -- 1. Register (4G kamerani "uyg'otish" / marshrut tayyorlash) ----------
    def register(self) -> bool:
        with self._connect(self.cfg.register_port) as s:
            pkt = struct.pack("<II", 0x00AC, 0x03F4) + self.domain.encode().ljust(48, b"\0")
            pkt += struct.pack("<II", self.cfg.stream_port, self.cfg.device_id)
            s.sendall(pkt.ljust(64, b"\0"))
            resp = s.recv(256)
        ok = len(resp) >= 8 and struct.unpack_from("<I", resp, 4)[0] == 1
        log.info("register: %s", "OK" if ok else f"status={resp[4:8].hex() if len(resp) >= 8 else 'bo`sh'}")
        return ok

    # -- 2. Login --------------------------------------------------------------
    def login(self) -> Session:
        rk = random_key()
        params = {
            "version": 31, "phoneType": 1012,
            "deviceId": self.cfg.device_id, "domain": self.domain,
            "port": self.cfg.stream_port, "accountId": 11,
            "username": str(self.cfg.device_id),
            "password": encrypt_password(self.cfg.password, rk),
            "randomKey": rk, "connectType": 0, "securityLevel": 1,
            "agora": 0, "ectx": int(time.time()), "p2pIdx": 0,
        }
        body = json.dumps({"id": secrets.randbelow(10**8), "method": "login", "params": params},
                          separators=(",", ":")).encode()
        pkt = bytes([0x00, 0x03, 0x00, 0xFE]) + struct.pack("<H", len(body)) + b"\0\0" + body
        with self._connect(self.cfg.api_port) as s:
            s.sendall(pkt)
            data = bytearray()
            deadline = time.monotonic() + self.cfg.timeout
            resp = None
            while time.monotonic() < deadline:
                chunk = s.recv(8192)
                if not chunk:
                    break
                data += chunk
                try:
                    resp = _extract_json(data.decode("utf-8", errors="ignore"))
                except ValueError:
                    resp = None
                if resp is not None:
                    break
        if resp is None:
            raise V380Error("login: serverdan JSON javob kelmadi")
        v = resp.get("v380")
        if not v or v.get("handle") is None:
            code = (resp.get("result") or {}).get("code")
            safe = {k: resp.get(k) for k in ("result", "error") if k in resp}
            # result.code != 0 odatda noto'g'ri parol yoki ID
            if code not in (None, 0):
                raise AuthError(f"login rad etildi: {json.dumps(safe, ensure_ascii=False)}")
            raise V380Error(f"login: kutilmagan javob {json.dumps(safe, ensure_ascii=False)}")
        info = v.get("pri") or {}
        log.info("login OK (audio=%s, battery=%s)", info.get("audio"), info.get("battery"))
        return Session(v.get("session"), v["handle"], info, new_cipher(v["handle"]))

    # -- 3. Oqim soketi ---------------------------------------------------------
    def open_stream(self, sess: Session) -> socket.socket:
        s = self._connect(self.cfg.stream_port)
        try:
            pkt = struct.pack("<II", 0x012D, 0x03EA) + self.domain.encode().ljust(48, b"\0")
            pkt += struct.pack("<HHH", 0, 0x13BA, 0)
            pkt += struct.pack("<III", self.cfg.device_id, sess.handle & 0xFFFFFFFF,
                               (sess.session or 0) & 0xFFFFFFFF)
            s.sendall(pkt.ljust(256, b"\0"))
            resp = _recv_exact(s, 12)
            if resp[:2] != b"\x91\x01":
                raise V380Error(f"oqim: kutilmagan javob {resp[:4].hex()}")
            status = struct.unpack_from("<i", resp, 8)[0]
            if status != 4:
                raise V380Error(f"oqim: autentifikatsiya rad etildi (status={status})")
            s.sendall(bytes.fromhex("2f010000013000000000000000000000").ljust(256, b"\0"))
            s.sendall(KEEPALIVE)
            log.info("oqim ochildi")
            return s
        except Exception:
            s.close()
            raise


KEEPALIVE = bytes.fromhex("01210000000000000010000000000000")

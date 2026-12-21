"""
V380 shifrlash funksiyalari.

Asos: https://github.com/j-bloggs/v380-4g-stream (MIT, THIRD_PARTY_LICENSE_v380-4g-stream.txt).
O'zgarishlar: audio olib tashlandi; testlar uchun teskari (encrypt) funksiya qo'shildi.
Algoritmning o'zi codec'ga bog'liq emas: kadr baytlari shifrlanadi, H.264 bo'ladimi
yoki H.265 - farqi yo'q.
"""

import base64
import secrets
import struct

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

_MAGIC_1 = 0x618123462C14795C
_MAGIC_2 = 0x82800DF0
_V380_KEY = b"macrovideo+*#!^@"  # V380 ilovasidagi statik kalit (upstream'dan)


def aes_key_from_handle(handle: int) -> bytes:
    """Sessiya 'handle' qiymatidan video AES kalitini hosil qiladi."""
    key = bytearray(16)
    key[0:4] = struct.pack("<I", handle & 0xFFFFFFFF)
    key[4:12] = struct.pack("<Q", _MAGIC_1)
    key[12:16] = struct.pack("<I", _MAGIC_2)
    return bytes(key)


def new_cipher(handle: int):
    return AES.new(aes_key_from_handle(handle), AES.MODE_ECB)


def random_key() -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(16))


def encrypt_password(password: str, rnd_key: str) -> str:
    """Parolni login so'rovi uchun ikki qavatli AES bilan o'raydi (ilova bilan bir xil)."""
    layer1 = AES.new(_V380_KEY, AES.MODE_ECB).encrypt(pad(password.encode("utf-8"), 16))
    layer2 = AES.new(rnd_key.encode(), AES.MODE_ECB).encrypt(pad(layer1, 16))
    return base64.b64encode(layer2).decode()


def _apply_64_80(data: bytes, block_fn) -> bytes:
    """64 bayt AES, 16 bayt ochiq, takrorlanadi. Oxirgi <64 bayt ochiq qoladi."""
    out = bytearray()
    pos, n = 0, len(data)
    while pos < n:
        if n - pos >= 64:
            out += block_fn(data[pos:pos + 64])
            pos += 64
            raw = min(16, n - pos)
            out += data[pos:pos + raw]
            pos += raw
        else:
            out += data[pos:]
            break
    return bytes(out)


def decrypt_64_80(data: bytes, cipher) -> bytes:
    return _apply_64_80(data, cipher.decrypt)


def encrypt_64_80(data: bytes, cipher) -> bytes:
    """Faqat testlar (soxta kamera) uchun."""
    return _apply_64_80(data, cipher.encrypt)

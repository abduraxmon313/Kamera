"""
Kamera parolini Windows Credential Manager'ga xavfsiz saqlash.

    python -m tools.set_password            # saqlash / yangilash
    python -m tools.set_password --delete   # o'chirish

Parol ekranda ko'rinmaydi, faylga yozilmaydi.
Bu - V380 Pro ilovasidagi "Password" bo'limidagi QURILMA paroli (akkaunt paroli emas).
"""

import argparse
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import keyring  # noqa: E402

from v380cam.config import KEYRING_SERVICE, load_config  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--delete", action="store_true")
    args = ap.parse_args()
    dev = str(load_config(require_password=False).device_id)
    if args.delete:
        keyring.delete_password(KEYRING_SERVICE, dev)
        print(f"[+] {dev} paroli o'chirildi")
        return
    pw = getpass.getpass(f"Kamera {dev} qurilma paroli: ")
    if pw != getpass.getpass("Yana bir marta: "):
        sys.exit("[!] Parollar mos kelmadi")
    keyring.set_password(KEYRING_SERVICE, dev, pw)
    print(f"[+] Saqlandi ({keyring.get_keyring().__class__.__name__}). Endi: python -m tools.probe")


if __name__ == "__main__":
    main()

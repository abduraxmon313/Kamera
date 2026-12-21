"""
Sozlamalarni o'qish. Parol tartibi:
  1) Windows Credential Manager (keyring)  <- tavsiya etiladi
  2) V380_PASSWORD muhit o'zgaruvchisi    <- VPS/Docker uchun
Parol hech qachon buyruq qatori argumenti sifatida qabul qilinmaydi
(u jarayonlar ro'yxatida va terminal tarixida ko'rinib qoladi).
"""

import logging
import os
import sys

from .cloud import DEFAULT_SERVER, CloudConfig

KEYRING_SERVICE = "v380-monitor"


def _load_dotenv():
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    load_dotenv(os.path.join(here, ".env"))


def get_password(device_id: int) -> str:
    try:
        import keyring
        pw = keyring.get_password(KEYRING_SERVICE, str(device_id))
        if pw:
            return pw
    except Exception:
        pass
    pw = os.environ.get("V380_PASSWORD")
    if pw:
        return pw
    sys.exit("[!] Kamera paroli topilmadi. Avval:  python -m tools.set_password")


def load_config(require_password: bool = True) -> CloudConfig:
    _load_dotenv()
    dev = os.environ.get("V380_DEVICE_ID", "").strip()
    if not dev.isdigit():
        sys.exit("[!] .env faylida V380_DEVICE_ID (faqat raqam) ko'rsatilmagan")
    device_id = int(dev)
    return CloudConfig(
        device_id=device_id,
        password=get_password(device_id) if require_password else "",
        server=os.environ.get("V380_SERVER", "").strip() or DEFAULT_SERVER,
        api_port=int(os.environ.get("V380_API_PORT", 8089)),
        register_port=int(os.environ.get("V380_REGISTER_PORT", 8900)),
        stream_port=int(os.environ.get("V380_STREAM_PORT", 8800)),
    )


def watchdog_sec() -> float:
    return float(os.environ.get("V380_WATCHDOG_SEC", 20))


def setup_logging(verbose: bool = False, logfile: str = None):
    handlers = [logging.StreamHandler()]
    if logfile:
        os.makedirs(os.path.dirname(logfile) or ".", exist_ok=True)
        handlers.append(logging.FileHandler(logfile, encoding="utf-8"))
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        datefmt="%H:%M:%S", handlers=handlers)

"""Vositalar uchun umumiy: argumentlar, kamera yoki soxta kamera tanlash, formatlash."""

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from v380cam.config import load_config, setup_logging, watchdog_sec  # noqa: E402
from v380cam.source import CameraStream  # noqa: E402


def base_parser(desc: str) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=desc)
    p.add_argument("--fake", choices=["h264", "hevc"],
                   help="Haqiqiy kamera o'rniga ichki soxta kamerani ishlatish (demo/test)")
    p.add_argument("-v", "--verbose", action="store_true")
    return p


class Opened:
    """`with open_stream(args) as cs:` - oqimni (va kerak bo'lsa soxta serverni) ochib-yopadi."""

    def __init__(self, args, **kw):
        self.args, self.kw, self.fake = args, kw, None

    def __enter__(self) -> CameraStream:
        setup_logging(self.args.verbose, os.path.join(ROOT, "logs", "v380.log"))
        if self.args.fake:
            from tests.fake_v380 import FakeV380
            self.fake = FakeV380(codec=self.args.fake).start()
            cfg = self.fake.cloud_config()
        else:
            cfg = load_config()
        self.kw.setdefault("watchdog_sec", watchdog_sec())
        self.cs = CameraStream(cfg, **self.kw).start()
        return self.cs

    def __exit__(self, *exc):
        self.cs.stop()
        if self.fake:
            self.fake.stop()


def wait_first_key(cs: CameraStream, timeout: float = 60.0):
    """Birinchi kalit kadrni kutadi (dekodlash undan boshlanadi)."""
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        f = cs.get(1.0)
        if f is not None and f.is_key:
            return f
    return None


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.2f} TB"


def stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")

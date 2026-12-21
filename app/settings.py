"""Railway Variables (muhit o'zgaruvchilari) dan sozlamalarni o'qish."""

import os
from dataclasses import dataclass, field
from typing import FrozenSet, Optional

from v380cam.source import CamConfig


def _env(name, default=None):
    v = os.environ.get(name)
    return v.strip() if v and v.strip() else default


@dataclass
class Settings:
    bot_token: str = field(repr=False)
    allowed_users: FrozenSet[int]
    public_url: str
    port: int
    fake_camera: Optional[str]           # "h264"/"hevc" - kamerasiz demo
    camera: Optional[CamConfig]
    stream_mode: str                     # on_demand | always
    idle_stop_sec: int
    max_fps: float
    max_width: int
    jpeg_quality: int
    watchdog_sec: float
    clip_max_sec: int
    sd_clip_max_sec: int
    db_url: Optional[str] = None
    frigate_token: Optional[str] = None   # Frigate oqimni o'qishi uchun maxfiy kalit
    frigate_url: Optional[str] = None     # Frigate API manzili (masalan http://frigate.railway.internal:5000)

    @classmethod
    def from_env(cls) -> "Settings":
        token = _env("BOT_TOKEN")
        if not token:
            raise SystemExit("BOT_TOKEN o'rnatilmagan (Railway > Variables)")
        users = frozenset(int(x) for x in (_env("ALLOWED_USER_IDS", "")).replace(" ", "").split(",") if x)
        if not users:
            raise SystemExit("ALLOWED_USER_IDS o'rnatilmagan: kamerani faqat ruxsat berilgan "
                             "Telegram ID'lar ko'ra oladi (masalan: 123456789,987654321)")
        domain = _env("RAILWAY_PUBLIC_DOMAIN")
        public_url = _env("PUBLIC_URL") or (f"https://{domain}" if domain else "")
        fake = _env("FAKE_CAMERA")
        cam = None
        if not fake:
            dev, pw = _env("V380_DEVICE_ID"), _env("V380_PASSWORD")
            if not (dev and dev.isdigit() and pw):
                raise SystemExit("V380_DEVICE_ID va V380_PASSWORD o'rnatilmagan "
                                 "(yoki demo uchun FAKE_CAMERA=h264)")
            cam = CamConfig(device_id=int(dev), password=pw,
                            username=_env("V380_USERNAME", "admin"),
                            port=int(_env("V380_PORT", 8800)),
                            relay=_env("V380_RELAY", "") or _env("V380_SERVER", ""),
                            hd=_env("V380_HD", "1") not in ("0", "false", "no"))
        mode = _env("STREAM_MODE", "on_demand")
        if mode not in ("on_demand", "always"):
            raise SystemExit("STREAM_MODE faqat on_demand yoki always bo'lishi mumkin")
        return cls(
            bot_token=token, allowed_users=users, public_url=public_url.rstrip("/"),
            port=int(_env("PORT", 8080)), fake_camera=fake, camera=cam,
            stream_mode=mode, idle_stop_sec=int(_env("IDLE_STOP_SEC", 60)),
            max_fps=float(_env("MAX_FPS", 8)), max_width=int(_env("MAX_WIDTH", 1280)),
            jpeg_quality=int(_env("JPEG_QUALITY", 70)),
            watchdog_sec=float(_env("V380_WATCHDOG_SEC", 20)),
            clip_max_sec=int(_env("CLIP_MAX_SEC", 60)),
            sd_clip_max_sec=int(_env("SD_CLIP_MAX_SEC", 300)),
            db_url=_env("DATABASE_URL"),
            frigate_token=_env("FRIGATE_TOKEN"),
            frigate_url=(_env("FRIGATE_URL") or "").rstrip("/") or None,
        )

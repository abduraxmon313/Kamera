"""Kirish nuqtasi: python -m app.main  (Railway shu buyruqni ishga tushiradi)."""

import asyncio
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from aiohttp import web  # noqa: E402

from app.admins import AdminStore  # noqa: E402
from app.bot import build_bot  # noqa: E402
from app.hub import CameraHub  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.web import build_app  # noqa: E402


async def main():
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    s = Settings.from_env()
    logging.info("ishga tushdi: mode=%s, url=%s, demo=%s, ruxsatli foydalanuvchilar=%d",
                 s.stream_mode, s.public_url or "-", s.fake_camera or "yo'q", len(s.allowed_users))
    hub = CameraHub(s)
    store = AdminStore(s.allowed_users, s.db_url)
    await store.init()
    bot, dp, notifier = build_bot(s, hub, store)
    runner = web.AppRunner(build_app(s, hub, notifier, store))
    await runner.setup()
    await web.TCPSite(runner, None, s.port).start()   # IPv4 + IPv6 (Railway ichki tarmog'i IPv6)
    logging.info("veb-server: port %d", s.port)
    watcher = asyncio.create_task(hub.idle_watcher())
    try:
        await dp.start_polling(bot)
    finally:
        watcher.cancel()
        hub.close()
        await store.close()
        await runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass

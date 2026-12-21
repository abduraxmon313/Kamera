"""Mini app uchun veb-server: sahifa, jonli video (WebSocket orqali JPEG), API."""

import asyncio
import json
import logging
import os

from aiohttp import WSMsgType, web

from .tg_auth import verify_init_data

log = logging.getLogger("web")
STATIC = os.path.join(os.path.dirname(__file__), "static")


def build_app(settings, hub, notifier) -> web.Application:
    app = web.Application()

    def auth(init_data: str):
        user = verify_init_data(init_data, settings.bot_token)
        if not user or user.get("id") not in settings.allowed_users:
            return None
        return user

    def auth_req(request):
        user = auth(request.headers.get("X-Init-Data", ""))
        if not user:
            raise web.HTTPForbidden(text="ruxsat yo'q")
        return user

    async def index(_):
        resp = web.FileResponse(os.path.join(STATIC, "index.html"))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def healthz(_):
        return web.json_response({"ok": True})

    async def status(request):
        auth_req(request)
        return web.json_response(hub.status())

    async def snapshot(request):
        user = auth_req(request)
        jpg = await hub.snapshot()
        if not jpg:
            return web.json_response({"ok": False, "error": "kameradan kadr kelmadi"}, status=504)
        await notifier.send_photo(user["id"], jpg, "📸 Mini app'dan olingan rasm")
        return web.json_response({"ok": True})

    async def clip(request):
        user = auth_req(request)
        try:
            sec = int((await request.json()).get("seconds", 30))
        except Exception:
            sec = 30
        asyncio.create_task(notifier.send_clip(user["id"], sec))
        return web.json_response({"ok": True, "seconds": min(sec, settings.clip_max_sec)})

    async def ws_live(request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        # birinchi xabar - initData (URL'da yubormaymiz: loglarda qolmasin)
        try:
            msg = await ws.receive(timeout=10)
        except asyncio.TimeoutError:
            await ws.close(code=4401)
            return ws
        user = auth(msg.data if msg.type == WSMsgType.TEXT else "")
        if not user:
            await ws.send_str(json.dumps({"type": "error", "error": "ruxsat yo'q"}))
            await ws.close(code=4403)
            return ws
        log.info("jonli ko'rish: %s (%s)", user.get("first_name"), user["id"])
        hub.acquire()

        async def reader():
            async for _ in ws:
                pass

        rtask = asyncio.create_task(reader())
        seq, last_status = -1, 0.0
        loop = asyncio.get_running_loop()
        try:
            while not ws.closed and not rtask.done():
                seq, jpg = await asyncio.to_thread(hub.wait_jpeg, seq, 1.0)
                if jpg:
                    await ws.send_bytes(jpg)
                if loop.time() - last_status > 2:
                    last_status = loop.time()
                    await ws.send_str(json.dumps({"type": "status", **hub.status()}))
        except (ConnectionResetError, RuntimeError):
            pass
        finally:
            hub.release()
            rtask.cancel()
        return ws

    app.router.add_get("/", index)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/api/status", status)
    app.router.add_post("/api/snapshot", snapshot)
    app.router.add_post("/api/clip", clip)
    app.router.add_get("/ws", ws_live)
    app.router.add_static("/static/", STATIC)
    return app

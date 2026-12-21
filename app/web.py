"""
Mini app veb-serveri.

WebSocket /ws (birinchi xabar - Telegram initData):
  server -> mijoz: binar [0x01]+JPEG, [0x02]+PCM16 8kHz; matn JSON (status, play_pos, play_end, error, ok)
  mijoz -> server: matn JSON buyruqlar (live, play, speed, ptz, light, audio, talk);
                   binar = mikrofon PCM16 8kHz (gaplashish yoqilganda)
REST (X-Init-Data sarlavhasi bilan): /api/status, /api/recordings, /api/snapshot, /api/clip, /api/sd_clip
"""

import asyncio
import json
import logging
import os
from datetime import date

from aiohttp import WSMsgType, web

from v380cam.session import Recording

from .sd import SDService
from .tg_auth import verify_init_data

log = logging.getLogger("web")
STATIC = os.path.join(os.path.dirname(__file__), "static")
JPEG, PCM, VID = b"\x01", b"\x02", b"\x03"    # 0x03 = xom H.264 kadr (WebCodecs)


def build_app(settings, hub, notifier, store=None) -> web.Application:
    app = web.Application()
    sd = SDService(hub)
    app["sd"] = sd

    def _is_allowed(uid):
        if store is not None:
            return store.is_admin(uid)
        return uid in settings.allowed_users

    def auth(init_data: str):
        user = verify_init_data(init_data, settings.bot_token)
        if not user or not _is_allowed(user.get("id")):
            return None
        return user

    def auth_req(request):
        user = auth(request.headers.get("X-Init-Data", ""))
        if not user:
            raise web.HTTPForbidden(text="ruxsat yo'q")
        return user

    def rec_from(d: dict) -> Recording:
        return Recording(int(d["id"]), int(d.get("type", 1)), int(d["start"]), int(d["end"]))

    async def index(_):
        resp = web.FileResponse(os.path.join(STATIC, "index.html"))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    async def healthz(_):
        return web.json_response({"ok": True})

    async def status(request):
        auth_req(request)
        return web.json_response(hub.status())

    async def recordings(request):
        auth_req(request)
        try:
            d = date.fromisoformat(request.query.get("date", ""))
        except ValueError:
            return web.json_response({"ok": False, "error": "sana noto'g'ri"}, status=400)
        try:
            recs = await asyncio.to_thread(sd.list_day, d)
        except Exception as e:
            log.warning("SD ro'yxat xatosi: %s", e)
            return web.json_response({"ok": False, "error": str(e)}, status=502)
        return web.json_response({"ok": True, "items": [r.to_dict() for r in recs]})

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

    async def sd_clip(request):
        user = auth_req(request)
        try:
            body = await request.json()
            rec = rec_from(body["rec"])
            at = int(body.get("at", rec.start))
            sec = max(5, min(int(body.get("seconds", 60)), settings.sd_clip_max_sec))
        except Exception:
            return web.json_response({"ok": False, "error": "noto'g'ri so'rov"}, status=400)
        asyncio.create_task(notifier.send_sd_clip(user["id"], sd, rec, at, sec))
        return web.json_response({"ok": True, "seconds": sec})

    async def ws_handler(request):
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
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
        log.info("mini app: %s (%s)", user.get("first_name"), user["id"])
        await ViewerConn(ws, hub, sd).run()
        return ws

    app.router.add_get("/", index)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/recordings", recordings)
    app.router.add_post("/api/snapshot", snapshot)
    app.router.add_post("/api/clip", clip)
    app.router.add_post("/api/sd_clip", sd_clip)
    app.router.add_get("/ws", ws_handler)
    app.router.add_static("/static/", STATIC)
    return app


class ViewerConn:
    """Bitta mini app oynasi: jonli rejim yoki SD ijro rejimi."""

    def __init__(self, ws, hub, sd: SDService):
        self.ws, self.hub, self.sd = ws, hub, sd
        self.loop = asyncio.get_running_loop()
        self.out: asyncio.Queue = asyncio.Queue(maxsize=32)
        self.mode = None
        self.player = None
        self.audio_on = False
        self.talking = False
        self.live_task = None
        self.vcodec = "mjpeg"      # "mjpeg" (zaxira) yoki "h264" (WebCodecs, brauzer qo'llasa)
        self._vwait_key = True     # H.264: toza boshlash uchun kalit kadrni kutish

    # thread'lardan xavfsiz yuborish
    def _push(self, kind: bytes, data: bytes, droppable=True):
        def put():
            if self.out.full():
                if droppable:
                    return
                try:
                    self.out.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            self.out.put_nowait(kind + data)
        self.loop.call_soon_threadsafe(put)

    def _push_json(self, obj):
        self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._send_json(obj)))

    async def _send_json(self, obj):
        if not self.ws.closed:
            try:
                await self.ws.send_str(json.dumps(obj))
            except (ConnectionResetError, RuntimeError):
                pass

    def _on_pcm(self, pcm: bytes):
        if self.audio_on:
            self._push(PCM, pcm)

    def _on_vframe(self, f):
        """Xom H.264 kadrni WebCodecs tomoshabinga yuboradi (navbat to'lsa kalit kadrdan qayta boshlaydi)."""
        data = VID + bytes([1 if f.is_key else 0]) + f.data
        is_key = f.is_key
        def put():
            if self._vwait_key and not is_key:
                return
            if self.out.full():
                try:
                    while True:
                        self.out.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                if not is_key:
                    self._vwait_key = True
                    return
            self._vwait_key = False
            self.out.put_nowait(data)
        self.loop.call_soon_threadsafe(put)

    def _start_video(self):
        if self.vcodec == "h264":
            self._vwait_key = True
            self.hub.add_video_listener(self._on_vframe)
        else:
            self.hub.jpeg_acquire()
            self.live_task = asyncio.create_task(self._live_pump())

    def _stop_video(self):
        if self.vcodec == "h264":
            self.hub.remove_video_listener(self._on_vframe)
        else:
            self.hub.jpeg_release()
            if self.live_task:
                self.live_task.cancel()
                self.live_task = None

    # ---- rejimlar --------------------------------------------------------------
    async def start_live(self):
        await self.stop_play()
        if self.mode == "live":
            return
        self.mode = "live"
        self.hub.acquire()
        self.hub.add_audio_listener(self._on_pcm)
        self._start_video()

    async def stop_live(self):
        if self.mode != "live":
            return
        self.mode = None
        self.hub.remove_audio_listener(self._on_pcm)
        self._stop_video()
        self.hub.release()

    async def _live_pump(self):
        seq = -1
        while self.mode == "live":
            seq, jpg = await asyncio.to_thread(self.hub.wait_jpeg, seq, 1.0)
            if jpg and self.mode == "live":
                self._push(JPEG, jpg)

    async def start_play(self, d):
        await self.stop_live()
        await self.stop_play()
        rec = Recording(int(d["rec"]["id"]), int(d["rec"].get("type", 1)),
                        int(d["rec"]["start"]), int(d["rec"]["end"]))
        self.mode = "play"
        self.player = self.sd.player(
            rec, int(d.get("at", rec.start)), float(d.get("speed", 1)),
            on_jpeg=lambda j: self._push(JPEG, j),
            on_pcm=self._on_pcm,
            on_pos=lambda p: self._push_json({"type": "play_pos", "pos": p}),
            on_end=lambda r: self._push_json({"type": "play_end", "reason": r, "rec": rec.id}))

    async def stop_play(self):
        if self.player:
            p, self.player = self.player, None
            await asyncio.to_thread(p.stop)
        if self.mode == "play":
            self.mode = None

    # ---- asosiy sikl -------------------------------------------------------------
    async def run(self):
        sender = asyncio.create_task(self._sender())
        status = asyncio.create_task(self._status_loop())
        await self.start_live()
        try:
            async for msg in self.ws:
                if msg.type == WSMsgType.BINARY:
                    if self.talking:
                        try:
                            await asyncio.to_thread(self.hub.talk_feed, msg.data)
                        except OSError:
                            self.talking = False
                            await self._send_json({"type": "error", "error": "gaplashish uzildi"})
                elif msg.type == WSMsgType.TEXT:
                    try:
                        await self.handle(json.loads(msg.data))
                    except Exception as e:
                        log.warning("buyruq xatosi: %s", e)
                        await self._send_json({"type": "error", "error": str(e)})
        finally:
            sender.cancel()
            status.cancel()
            if self.talking:
                await asyncio.to_thread(self.hub.talk_stop)
            await self.stop_play()
            await self.stop_live()

    async def handle(self, m: dict):
        t = m.get("t")
        if t == "live":
            await self.start_live()
        elif t == "vmode":
            codec = "h264" if m.get("codec") == "h264" else "mjpeg"
            if codec != self.vcodec:
                if self.mode == "live":
                    self._stop_video()
                    self.vcodec = codec
                    self._start_video()
                else:
                    self.vcodec = codec
        elif t == "play":
            await self.start_play(m)
        elif t == "pause":
            await self.stop_play()        # oqimni to'xtatadi — oxirgi kadr ekranda muzlab qoladi
        elif t == "speed" and self.player:
            self.player.set_speed(float(m.get("speed", 1)))
        elif t == "ptz":
            await asyncio.to_thread(self.hub.ptz, m.get("dir"))
        elif t == "light":
            await asyncio.to_thread(self.hub.light, m.get("mode", "auto"))
            await self._send_json({"type": "ok", "msg": f"chiroq: {m.get('mode')}"})
        elif t == "audio":
            self.audio_on = bool(m.get("on"))
        elif t == "talk":
            if m.get("on"):
                await asyncio.to_thread(self.hub.talk_start)
                self.talking = True
            else:
                self.talking = False
                await asyncio.to_thread(self.hub.talk_stop)
            await self._send_json({"type": "talk", "on": self.talking})

    async def _sender(self):
        while True:
            data = await self.out.get()
            if self.ws.closed:
                return
            try:
                await self.ws.send_bytes(data)
            except (ConnectionResetError, RuntimeError):
                return

    async def _status_loop(self):
        while not self.ws.closed:
            await self._send_json({"type": "status", "view": self.mode, **self.hub.status()})
            await asyncio.sleep(2)

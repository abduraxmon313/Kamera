"""
To'liq avtomatik test (kamerasiz, soxta V380 server bilan):

    python -m tests.test_all
"""

import asyncio
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import av  # noqa: E402
import numpy as np  # noqa: E402
import cv2  # noqa: E402
from aiohttp import WSMsgType  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from app.hub import CameraHub  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.tg_auth import sign_init_data, verify_init_data  # noqa: E402
from app.web import build_app  # noqa: E402
from tests.fake_v380 import FakeV380  # noqa: E402
from v380cam import AuthError, CameraStream, V380Cloud  # noqa: E402
from v380cam.codec import detect_codec  # noqa: E402
from v380cam.crypto import decrypt_64_80, encrypt_64_80, new_cipher  # noqa: E402
from v380cam.protocol import PacketParser, build_packets  # noqa: E402

TOKEN = "123456:TEST-token"
OWNER, STRANGER = 1111, 2222
results = []


def check(name, cond, info=""):
    results.append((name, bool(cond)))
    print(f"  {'PASS' if cond else 'FAIL'}  {name} {info}")


def wait_until(fn, timeout):
    t = time.time()
    while time.time() - t < timeout:
        if fn():
            return True
        time.sleep(0.2)
    return False


def unit():
    print("\n== Birlik testlari")
    c = new_cipher(0x12345678)
    for n in (0, 15, 63, 64, 79, 80, 81, 1000, 4097):
        d = os.urandom(n)
        assert decrypt_64_80(encrypt_64_80(d, c), c) == d
    check("64/80 shifr ochish (turli uzunliklar)", True)
    frames = [(b"\0\0\0\x01\x67" + os.urandom(3000), True), (b"\0\0\0\x01\x41" + os.urandom(40), False),
              (b"\0\0\0\x01\x41" + os.urandom(900), False)]
    stream = b"".join(build_packets(encrypt_64_80(f, c) if (k or len(f) >= 64) else f, k, b"M" * 16)
                      for f, k in frames)
    stream = b"\x7f\x00junk" + stream          # sinxronizatsiyani tiklash
    p, got = PacketParser(c), []
    i = 0
    while i < len(stream):                     # tasodifiy bo'laklarda kelsin (TCP kabi)
        j = i + random.randint(1, 700)
        got += p.feed(stream[i:j])
        i = j
    check("paketlarni yig'ish (tasodifiy TCP bo'laklari)",
          [g.data for g in got] == [f for f, _ in frames] and [g.is_key for g in got] == [True, False, False])
    check("codec aniqlash H.264", detect_codec(b"\0\0\0\x01\x67\x42\0\0\0\0\x01\x68\xce\0\0\x01\x65\x88") == "h264")
    check("codec aniqlash H.265", detect_codec(b"\0\0\0\x01\x40\x01\x0c\0\0\0\x01\x42\x01\x01\0\0\x01\x26\x01\xaf") == "hevc")
    good = sign_init_data({"id": OWNER, "first_name": "A"}, TOKEN)
    check("initData: to'g'ri imzo", verify_init_data(good, TOKEN)["id"] == OWNER)
    check("initData: soxtalashtirilgan", verify_init_data(good.replace("1111", "2222"), TOKEN) is None)
    check("initData: boshqa bot token", verify_init_data(good, "999:other") is None)
    old = sign_init_data({"id": OWNER}, TOKEN, auth_date=int(time.time()) - 200000)
    check("initData: eskirgan", verify_init_data(old, TOKEN) is None)


def stream_tests(codec):
    print(f"\n== Oqim va qayta ulanish ({codec})")
    srv = FakeV380(codec=codec).start()
    cs = CameraStream(srv.cloud_config(), watchdog_sec=4, max_backoff=4).start()
    try:
        check("ulanish va kadrlar", wait_until(lambda: cs.stats.frames > 20, 15),
              f"frames={cs.stats.frames} codec={cs.stats.codec}")
        check(f"codec = {codec}", cs.stats.codec == codec)
        check("keepalive yuborilmoqda", wait_until(lambda: srv.keepalives >= 2, 12), f"n={srv.keepalives}")
        n = cs.stats.frames
        srv.drop()
        check("server uzsa -> qayta ulanish", wait_until(lambda: cs.stats.reconnects >= 1 and cs.stats.frames > n + 10, 20),
              f"reconnects={cs.stats.reconnects}")
        srv.outage(8)
        t = time.time()
        ok = wait_until(lambda: cs.stats.reconnects >= 2 and cs.stats.connected, 40)
        check("8 s internet yo'q -> tiklanish", ok, f"{time.time() - t:.1f} s, outages={cs.stats.outage_log[-1:]}")
        n = cs.stats.reconnects
        srv.stall(10)
        check("video to'xtasa -> watchdog qayta ulaydi", wait_until(lambda: cs.stats.reconnects > n, 25),
              f"xato='{cs.stats.last_error}'")
    finally:
        cs.stop()
        srv.stop()


def auth_test():
    srv = FakeV380().start()
    try:
        V380Cloud(srv.cloud_config(password="wrong")).login()
        check("noto'g'ri parol -> AuthError", False)
    except AuthError:
        check("noto'g'ri parol -> AuthError", True)
    finally:
        srv.stop()


class FakeNotifier:
    def __init__(self, hub):
        self.hub, self.photos, self.clips = hub, [], []

    async def send_photo(self, chat_id, jpg, caption=""):
        self.photos.append((chat_id, jpg))

    async def send_clip(self, chat_id, seconds):
        self.clips.append((chat_id, await self.hub.record_clip(seconds)))


async def web_tests():
    print("\n== Mini app server (WebSocket, API, on-demand)")
    os.environ.update({"BOT_TOKEN": TOKEN, "ALLOWED_USER_IDS": str(OWNER), "FAKE_CAMERA": "h264",
                       "IDLE_STOP_SEC": "3", "MAX_FPS": "10"})
    s = Settings.from_env()
    hub = CameraHub(s)
    notifier = FakeNotifier(hub)
    watcher = asyncio.create_task(hub.idle_watcher())
    client = TestClient(TestServer(build_app(s, hub, notifier)))
    await client.start_server()
    owner = sign_init_data({"id": OWNER, "first_name": "Ega"}, TOKEN)
    stranger = sign_init_data({"id": STRANGER}, TOKEN)
    try:
        r = await client.get("/")
        check("mini app sahifasi", r.status == 200 and "telegram-web-app.js" in await r.text())
        check("status: imzosiz -> 403", (await client.get("/api/status")).status == 403)
        check("status: begona foydalanuvchi -> 403",
              (await client.get("/api/status", headers={"X-Init-Data": stranger})).status == 403)
        check("oqim boshida o'chiq (on_demand)", not hub.status()["running"])

        ws = await client.ws_connect("/ws")
        await ws.send_str(stranger)
        msg = await ws.receive()
        await ws.receive()
        check("WS: begona foydalanuvchi rad etildi", "ruxsat" in (msg.data or "") and ws.closed)

        ws = await client.ws_connect("/ws")
        await ws.send_str(owner)
        jpgs, statuses, t = [], [], time.time()
        while time.time() - t < 15 and len(jpgs) < 25:
            m = await ws.receive(timeout=10)
            if m.type == WSMsgType.BINARY:
                jpgs.append(m.data)
            elif m.type == WSMsgType.TEXT:
                statuses.append(m.data)
        img = cv2.imdecode(np.frombuffer(jpgs[-1], np.uint8), cv2.IMREAD_COLOR) if jpgs else None
        fps = len(jpgs) / (time.time() - t)
        check("WS: jonli JPEG kadrlar", len(jpgs) >= 25 and img is not None,
              f"{len(jpgs)} kadr, {fps:.1f} fps, {img.shape if img is not None else None}")
        check("WS: holat xabarlari", any('"connected": true' in x for x in statuses))
        os.makedirs(os.path.join(os.path.dirname(__file__), "..", "snapshots"), exist_ok=True)
        cv2.imwrite(os.path.join(os.path.dirname(__file__), "..", "snapshots", "test_live.jpg"), img)

        r = await client.post("/api/snapshot", headers={"X-Init-Data": owner})
        check("rasm olish -> botga", (await r.json())["ok"] and notifier.photos and notifier.photos[0][0] == OWNER)

        r = await client.post("/api/clip", headers={"X-Init-Data": owner}, json={"seconds": 4})
        check("klip so'rovi qabul qilindi", (await r.json())["ok"])
        for _ in range(60):
            if notifier.clips:
                break
            await asyncio.sleep(0.5)
        path = notifier.clips[0][1] if notifier.clips else None
        info = ""
        ok = False
        if path and os.path.exists(path):
            with av.open(path) as c:
                v = c.streams.video[0]
                nframes = sum(1 for _ in c.decode(v))
                dur = float(c.duration / 1e6) if c.duration else 0
                info = f"{v.codec_context.name} {v.codec_context.width}x{v.codec_context.height} {nframes} kadr {dur:.1f}s"
                ok = v.codec_context.name == "h264" and nframes > 30 and 3 <= dur <= 7
            os.remove(path)
        check("MP4 klip to'g'ri (o'ynatsa bo'ladi)", ok, info)

        await ws.close()
        ok = False
        for _ in range(40):
            await asyncio.sleep(0.5)
            if not hub.status()["running"]:
                ok = True
                break
        check("tomoshabin ketgach oqim o'chdi (trafik tejash)", ok)
        jpg = await hub.snapshot()
        check("o'chgan oqim rasm so'ralganda qayta yonadi", jpg is not None)
    finally:
        watcher.cancel()
        await client.close()
        hub.close()


if __name__ == "__main__":
    unit()
    auth_test()
    stream_tests("h264")
    stream_tests("hevc")
    asyncio.run(web_tests())
    bad = [n for n, ok in results if not ok]
    print(f"\nNATIJA: {len(results) - len(bad)}/{len(results)} o'tdi")
    sys.exit(1 if bad else 0)

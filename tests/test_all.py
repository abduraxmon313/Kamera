"""
To'liq avtomatik test (kamerasiz, soxta V380 bulut bilan):

    python -m tests.test_all
"""

import asyncio
import json
import math
import os
import struct
import sys
import time
from datetime import date
from fractions import Fraction

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import av  # noqa: E402
import cv2  # noqa: E402
import numpy as np  # noqa: E402
from aiohttp import WSMsgType  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from app.hub import CameraHub  # noqa: E402
from app.settings import Settings  # noqa: E402
from app.tg_auth import sign_init_data, verify_init_data  # noqa: E402
from app.web import build_app  # noqa: E402
from tests.fake_v380 import FakeV380  # noqa: E402
from v380cam import CameraStream, CredentialError, V380Session  # noqa: E402
from v380cam.audio import AudioDecoder, ImaBlockEncoder  # noqa: E402
from v380cam.codec import detect_codec  # noqa: E402
from v380cam.session import decrypt_video, encrypt_video, media_key  # noqa: E402

TOKEN = "123456:TEST-token"
OWNER, STRANGER = 1111, 2222
results = []
SNAP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "snapshots")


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


def dominant_hz(pcm: bytes, rate=8000):
    a = np.frombuffer(pcm, "<i2").astype(float)
    if len(a) < 1024:
        return 0
    spec = np.abs(np.fft.rfft(a[:8192] * np.hanning(len(a[:8192]))))
    return float(np.argmax(spec[1:]) + 1) * rate / len(a[:8192])


def mp4_info(path):
    with av.open(path) as c:
        v = c.streams.video[0]
        n = sum(1 for _ in c.decode(v))
        return v.codec_context.name, n, float(c.duration / 1e6) if c.duration else 0.0


def unit():
    print("\n== Birlik testlari")
    k = media_key(0x12345678)
    for n in (0, 15, 63, 64, 79, 80, 81, 1000, 4097):
        d = os.urandom(n)
        assert decrypt_video(k, encrypt_video(k, d)) == d
    check("64/80 shifr ochish (turli uzunliklar)", True)
    tone = [int(9000 * math.sin(2 * math.pi * 500 * i / 8000)) for i in range(505 * 20)]
    enc, dec = ImaBlockEncoder(), AudioDecoder()
    pcm = b"".join(dec.decode("ima_block", enc.encode(tone[i:i + 505])) for i in range(0, len(tone), 505))
    check("IMA ADPCM kodlash/ochish (500 Hz)", abs(dominant_hz(pcm) - 500) < 15, f"{dominant_hz(pcm):.0f} Hz")
    alaw = AudioDecoder().decode("alaw", bytes([0xD5, 0x55, 0x2A]))
    check("G.711 A-law", struct.unpack("<3h", alaw) == (8, -8, -32256), str(struct.unpack("<3h", alaw)))
    check("codec aniqlash H.264", detect_codec(b"\0\0\0\x01\x67\x42\0\0\0\0\x01\x68\xce\0\0\x01\x65\x88") == "h264")
    check("codec aniqlash H.265", detect_codec(b"\0\0\0\x01\x40\x01\x0c\0\0\0\x01\x42\x01\x01\0\0\x01\x26\x01\xaf") == "hevc")
    good = sign_init_data({"id": OWNER, "first_name": "A"}, TOKEN)
    check("initData: to'g'ri imzo", verify_init_data(good, TOKEN)["id"] == OWNER)
    check("initData: soxtalashtirilgan", verify_init_data(good.replace("1111", "2222"), TOKEN) is None)
    check("initData: boshqa bot token", verify_init_data(good, "999:other") is None)
    old = sign_init_data({"id": OWNER}, TOKEN, auth_date=int(time.time()) - 200000)
    check("initData: eskirgan", verify_init_data(old, TOKEN) is None)


def protocol_tests():
    print("\n== Ulanish (dispatch, login variantlari, parol)")
    srv = FakeV380().start()
    try:
        s = V380Session(srv.device_id, srv.password, port=srv.port).connect()
        check("dispatch -> relay topildi (ishlamaydiganini o'tkazib)", s.relay == "127.0.0.1" and srv.dispatch_calls == 1)
        check("login: 'admin' rad etilsa kamera ID bilan kiradi", srv.login_variants[-1][1] == str(srv.device_id),
              str(srv.login_variants))
        check("media shifrlash kaliti olindi", s.encrypted and s.ticket == srv.ticket)
        try:
            V380Session(srv.device_id, "xato-parol", port=srv.port).connect()
            check("noto'g'ri parol aniqlanadi", False)
        except CredentialError as e:
            check("noto'g'ri parol aniqlanadi", "parol" in str(e), str(e))
        try:
            V380Session(99999999, srv.password, port=srv.port, relay="127.0.0.1").connect()
            check("noto'g'ri ID aniqlanadi", False)
        except CredentialError as e:
            check("noto'g'ri ID aniqlanadi", "ID" in str(e), str(e))
    finally:
        srv.stop()


def stream_tests(codec):
    print(f"\n== Jonli oqim va qayta ulanish ({codec})")
    srv = FakeV380(codec=codec).start()
    audio = []
    cs = CameraStream(srv.cam_config(), watchdog_sec=4, max_backoff=4, on_audio=audio.append).start()
    try:
        check("video kadrlar", wait_until(lambda: cs.stats.frames > 20, 15),
              f"frames={cs.stats.frames} codec={cs.stats.codec}")
        check(f"codec = {codec}", cs.stats.codec == codec)
        check("kamera ovozi keldi", wait_until(lambda: len(audio) > 10, 5), f"{len(audio)} kadr")
        cs.ptz("up")
        cs.ptz(None)
        cs.set_light("auto")
        check("PTZ va chiroq buyruqlari", wait_until(lambda: srv.controls[-3:] == [
            ("ptz", (1000, 1003)), ("ptz", (1000, 1000)), ("light", "auto")], 3), str(srv.controls[-3:]))
        n = cs.stats.frames
        srv.drop()
        check("server uzsa -> qayta ulanish", wait_until(lambda: cs.stats.reconnects >= 1 and cs.stats.frames > n + 10, 20),
              f"reconnects={cs.stats.reconnects}")
        srv.outage(8)
        t = time.time()
        check("8 s internet yo'q -> tiklanish", wait_until(lambda: cs.stats.reconnects >= 2 and cs.stats.connected, 40),
              f"{time.time() - t:.1f} s")
        n = cs.stats.reconnects
        srv.stall(10)
        check("video to'xtasa -> watchdog qayta ulaydi", wait_until(lambda: cs.stats.reconnects > n, 25),
              f"xato='{cs.stats.last_error}'")
    finally:
        cs.stop()
        srv.stop()


class FakeNotifier:
    def __init__(self, hub):
        self.hub, self.photos, self.clips, self.sd_clips = hub, [], [], []

    async def send_photo(self, chat_id, jpg, caption=""):
        self.photos.append((chat_id, jpg))

    async def send_clip(self, chat_id, seconds):
        self.clips.append((chat_id, await self.hub.record_clip(seconds)))

    async def send_sd_clip(self, chat_id, sd, rec, at, seconds):
        self.sd_clips.append((chat_id, await asyncio.to_thread(sd.clip, rec, at, seconds)))


async def recv_until(ws, pred, timeout):
    t = time.time()
    while time.time() - t < timeout:
        try:
            m = await ws.receive(timeout=max(0.1, timeout - (time.time() - t)))
        except asyncio.TimeoutError:
            break
        if m.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
            break
        r = pred(m)
        if r:
            return r
    return None


async def web_tests():
    print("\n== Mini app server (WebSocket, API)")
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
    H = {"X-Init-Data": owner}
    os.makedirs(SNAP_DIR, exist_ok=True)
    try:
        r = await client.get("/")
        check("mini app sahifasi", r.status == 200 and "telegram-web-app.js" in await r.text())
        check("API: imzosiz -> 403", (await client.get("/api/status")).status == 403)
        check("API: begona foydalanuvchi -> 403",
              (await client.get("/api/recordings?date=2026-12-20", headers={"X-Init-Data": stranger})).status == 403)
        check("oqim boshida o'chiq (on_demand)", not hub.status()["running"])

        ws = await client.ws_connect("/ws")
        await ws.send_str(stranger)
        msg = await ws.receive()
        check("WS: begona foydalanuvchi rad etildi", "ruxsat" in (msg.data or ""))
        await ws.close()

        ws = await client.ws_connect("/ws")
        await ws.send_str(owner)
        jpgs, t = [], time.time()
        while time.time() - t < 15 and len(jpgs) < 20:
            m = await ws.receive(timeout=10)
            if m.type == WSMsgType.BINARY and m.data[0] == 1:
                jpgs.append(m.data[1:])
        img = cv2.imdecode(np.frombuffer(jpgs[-1], np.uint8), cv2.IMREAD_COLOR) if jpgs else None
        check("jonli video (JPEG)", len(jpgs) >= 20 and img is not None, f"{len(jpgs)} kadr {img.shape if img is not None else ''}")
        cv2.imwrite(os.path.join(SNAP_DIR, "test_live.jpg"), img)

        await ws.send_str(json.dumps({"t": "audio", "on": True}))
        pcm = bytearray()
        await recv_until(ws, lambda m: m.type == WSMsgType.BINARY and m.data[0] == 2
                         and (pcm.extend(m.data[1:]) or len(pcm) > 16000), 8)
        check("kamera ovozi mini app'ga (440 Hz ohang)", abs(dominant_hz(bytes(pcm)) - 440) < 15,
              f"{len(pcm)} bayt, {dominant_hz(bytes(pcm)):.0f} Hz")

        fake = hub._fake
        await ws.send_str(json.dumps({"t": "ptz", "dir": "right"}))
        await ws.send_str(json.dumps({"t": "ptz", "dir": None}))
        await ws.send_str(json.dumps({"t": "light", "mode": "on"}))
        ok = await asyncio.to_thread(wait_until, lambda: ("light", "on") in fake.controls
                                     and ("ptz", (1002, 1000)) in fake.controls, 5)
        check("PTZ va chiroq mini app'dan", ok, str(fake.controls[-3:]))

        await ws.send_str(json.dumps({"t": "talk", "on": True}))
        talk = await recv_until(ws, lambda m: m.type == WSMsgType.TEXT and json.loads(m.data).get("type") == "talk"
                                and json.loads(m.data), 10)
        tone = np.array([int(9000 * math.sin(2 * math.pi * 300 * i / 8000)) for i in range(8000)], "<i2")
        for i in range(0, len(tone), 1024):
            await ws.send_bytes(tone[i:i + 1024].tobytes())
            await asyncio.sleep(0.02)
        await asyncio.to_thread(wait_until, lambda: len(fake.talk_pcm) > 12000, 5)
        await ws.send_str(json.dumps({"t": "talk", "on": False}))
        check("gaplashish: ovoz kamera karnayiga yetdi (300 Hz)",
              talk and talk["on"] and abs(dominant_hz(bytes(fake.talk_pcm)) - 300) < 15,
              f"{len(fake.talk_pcm)} bayt, {dominant_hz(bytes(fake.talk_pcm)):.0f} Hz")

        r = await client.post("/api/snapshot", headers=H)
        check("rasm olish -> botga", (await r.json())["ok"] and notifier.photos[0][0] == OWNER)

        r = await client.post("/api/clip", headers=H, json={"seconds": 4})
        for _ in range(60):
            if notifier.clips:
                break
            await asyncio.sleep(0.5)
        path = notifier.clips[0][1] if notifier.clips else None
        info = mp4_info(path) if path else ("", 0, 0)
        check("jonli MP4 klip", info[0] == "h264" and info[1] > 30 and 3 <= info[2] <= 7, str(info))
        path and os.remove(path)

        # ---- SD-karta
        r = await client.get("/api/recordings?date=2026-12-20", headers=H)
        body = await r.json()
        items = body.get("items", [])
        check("SD: kunlik yozuvlar ro'yxati", len(items) == 3 and [i["type"] for i in items] == [1, 2, 3],
              str([(time.strftime('%H:%M', time.gmtime(i['start'])), i['type']) for i in items]))
        rec = items[1]
        await ws.send_str(json.dumps({"t": "play", "rec": rec, "at": rec["start"] + 10, "speed": 1}))
        positions, frames, t = [], [], time.time()
        while time.time() - t < 10 and len(frames) < 15:
            m = await ws.receive(timeout=10)
            if m.type == WSMsgType.TEXT and json.loads(m.data)["type"] == "play_pos":
                positions.append(json.loads(m.data)["pos"])
            elif m.type == WSMsgType.BINARY and m.data[0] == 1 and positions:
                frames.append(m.data[1:])     # faqat ijro boshlangandan keyingi kadrlar
        rate = (positions[-1] - positions[0]) / (time.time() - t) if len(positions) > 1 else 0
        check("SD: mini app'da ijro (to'g'ri joydan)", frames and positions and positions[0] >= rec["start"] + 10,
              f"{len(frames)} kadr, boshlanish {time.strftime('%H:%M:%S', time.gmtime(positions[0])) if positions else '-'}")
        cv2.imwrite(os.path.join(SNAP_DIR, "test_sd.jpg"), cv2.imdecode(np.frombuffer(frames[-1], np.uint8), 1))
        await ws.send_str(json.dumps({"t": "speed", "speed": 8}))
        p0, t0 = positions[-1], time.time()
        last = await recv_until(ws, lambda m: m.type == WSMsgType.TEXT and json.loads(m.data)["type"] == "play_pos"
                                and time.time() - t0 > 1.5 and json.loads(m.data)["pos"], 6)
        fast = (last - p0) / (time.time() - t0) if last else 0
        check("SD: 8× tezlik", fast > 4, f"{fast:.1f} s/s (1× da ~{rate:.1f})")
        end = await recv_until(ws, lambda m: m.type == WSMsgType.TEXT and json.loads(m.data)["type"] == "play_end"
                               and json.loads(m.data), 15)
        check("SD: yozuv oxiri xabar qilinadi", end and end["reason"] == "end", str(end))

        r = await client.post("/api/sd_clip", headers=H, json={"rec": items[0], "at": items[0]["start"] + 5, "seconds": 20})
        check("SD klip so'rovi qabul qilindi", (await r.json())["ok"])
        for _ in range(60):
            if notifier.sd_clips:
                break
            await asyncio.sleep(0.5)
        path = notifier.sd_clips[0][1] if notifier.sd_clips else None
        info = mp4_info(path) if path else ("", 0, 0)
        check("SD-kartadan MP4 yuklab olish (20 s)", info[0] == "h264" and 18 <= info[2] <= 22, str(info))
        path and os.remove(path)

        await ws.send_str(json.dumps({"t": "live"}))
        got = await recv_until(ws, lambda m: m.type == WSMsgType.TEXT and json.loads(m.data).get("view") == "live"
                               and json.loads(m.data).get("connected"), 15)
        check("SD dan jonliga qaytish", bool(got))

        await ws.close()
        ok = False
        for _ in range(40):
            await asyncio.sleep(0.5)
            if not hub.status()["running"]:
                ok = True
                break
        check("tomoshabin ketgach oqim o'chdi (trafik tejash)", ok)
        check("o'chgan oqim rasm so'ralganda qayta yonadi", await hub.snapshot() is not None)
    finally:
        watcher.cancel()
        await client.close()
        hub.close()


async def presence_tests():
    """Frigate integratsiyasi: eshik geometriyasi, o'rganish, MPEG-TS ko'prigi, kuzatuvchi, /api/door."""
    print("\n== Kirdi/chiqdi (Frigate), eshik, oqim ko'prigi")
    import math as _m
    import random as _r
    import tempfile as _tf
    from app.admins import AdminStore
    from app.doorgeo import direction
    from app.doorlearn import PersonDetector, Track, learn_door
    from app.presence import PresenceWatcher
    from app.restream import TsMuxer
    from v380cam.session import MediaFrame

    door = {"line": [[0.4, 0.2], [0.4, 0.9]], "inside": -1}
    check("eshik: chapdan o'ngga = kirdi", direction(door, [(0.1, 0.6), (0.7, 0.6)]) == "in")
    check("eshik: o'ngdan chapga = chiqdi", direction(door, [(0.7, 0.6), (0.1, 0.6)]) == "out")
    check("eshik: kirib qaytgan — hisoblanmaydi", direction(door, [(0.1, 0.6), (0.6, 0.6), (0.2, 0.6)]) is None)
    check("eshik: chiziqdan tashqarida o'tgan — hisoblanmaydi", direction(door, [(0.1, 0.02), (0.8, 0.02)]) is None)
    check("eshik: ostonada turib qolgan — hisoblanmaydi", direction(door, [(0.39, 0.6), (0.41, 0.6), (0.395, 0.6)]) is None)

    _r.seed(3)
    tracks = []
    for k in range(12):
        dx, dy = 0.30 + _r.uniform(-0.02, 0.02), 0.40
        a = _m.radians(_r.uniform(20, 70))
        pts = [(i * 0.2, dx + 0.4 * _m.cos(a) * i / 9, dy + 0.4 * _m.sin(a) * i / 9) for i in range(10)]
        if k % 2:
            pts = [(i * 0.2, x, y) for i, (_, x, y) in enumerate(reversed(pts))]
        tracks.append(Track(pts=pts, boxes=[(0, 0, 0, 0)] * 10))
    d = learn_door(tracks, 16 / 9)
    check("SD o'rganish: eshik joyi topildi", d and abs(d["center"][0] - 0.30) < 0.03 and abs(d["center"][1] - 0.40) < 0.03,
          str(d and d["center"]))
    check("SD o'rganish: eshikdan sahnaga yurish = kirdi (taxmin)",
          d and direction(d, [(0.30, 0.40), (0.55, 0.65)], d["aspect"]) == "in")
    det = PersonDetector()
    check("odam detektori yuklandi, bo'sh kadrda odam yo'q", det.detect(np.zeros((360, 640, 3), np.uint8)) == [])

    # MPEG-TS: qayta kodlamasdan
    enc = av.CodecContext.create("libx264", "w")
    enc.width, enc.height, enc.pix_fmt = 320, 240, "yuv420p"
    enc.time_base = Fraction(1, 15)
    enc.options = {"preset": "ultrafast", "tune": "zerolatency", "x264-params": "keyint=15:repeat-headers=1"}
    mux, out = TsMuxer(), b""
    for i in range(30):
        fr = av.VideoFrame.from_ndarray(np.full((240, 320, 3), i * 8, np.uint8), format="rgb24").reformat(format="yuv420p")
        fr.pts = i
        for pk in enc.encode(fr):
            out += mux.feed(MediaFrame("video", bytes(pk), pk.is_keyframe, 1000 + i * 66))
    tsf = os.path.join(_tf.gettempdir(), "kamera_test.ts")
    open(tsf, "wb").write(out)
    with av.open(tsf) as c:
        n = sum(1 for _ in c.decode(video=0))
    check("MPEG-TS ko'prigi: kadrlar qayta kodlanmasdan o'tdi", n >= 28 and out[:1] == b"\x47", f"{n} kadr")

    # sozlamalar ombori (fayl)
    f = os.path.join(_tf.gettempdir(), "kamera_test_admins.json")
    if os.path.exists(f):
        os.remove(f)
    st = AdminStore([OWNER], None, f)
    await st.init()
    await st.set("door", door)
    st2 = AdminStore([OWNER], None, f)
    await st2.init()
    check("eshik sozlamasi qayta ishga tushishda saqlanadi", st2.get("door") == door)

    # kuzatuvchi (soxta Frigate)
    class FakeFrigate:
        def __init__(self):
            self.evs = []

        async def events(self, after, limit=100):
            return self.evs

        async def crossing_photo(self, ev, door, ts, *, live=False):
            return b"jpg"

        async def close(self):
            pass

    ff, sent = FakeFrigate(), []

    async def send(kind, ev, name, jpg):
        sent.append((kind, name))

    reminded = []

    async def remind():
        reminded.append(1)

    w = PresenceWatcher(ff, st, send, remind)
    now = time.time()
    ev = lambda i, pts, name=None, end=True, label="person": {"id": f"e{i}", "label": label, "start_time": now,
                                               "end_time": now if end else None,
                                               "sub_label": [name, 0.95] if name else None,
                                               "data": {"path_data": [[p, now] for p in pts], "box": None}}
    ff.evs = [ev(0, [(0.1, 0.6), (0.7, 0.6)], "Ali")]           # ishga tushishdagi eski voqea — xabar yo'q
    w.start()
    await asyncio.sleep(0.3)
    ff.evs = [ev(1, [(0.1, 0.6), (0.7, 0.6)], "Ali"), ev(2, [(0.7, 0.6), (0.1, 0.6)]),
              ev(3, [(0.1, 0.6), (0.7, 0.6)], "Ali"), ev(4, [(0.1, 0.8), (0.2, 0.8)])]
    await asyncio.sleep(2.5)
    check("kuzatuvchi: eski voqealar haqida xabar bermaydi", ("in", "Ali") in sent and len(sent) == 2, str(sent))
    check("kuzatuvchi: tanish kirdi + begona chiqdi, takror va eshikdan o'tmagan yo'q",
          sent == [("in", "Ali"), ("out", None)], str(sent))
    ff.evs = [ev(6, [(0.1, 0.6), (0.7, 0.6)], label="car"), ev(7, [(0.7, 0.3), (0.75, 0.35)], label="car")]
    await asyncio.sleep(2.5)
    check("kuzatuvchi: mashina eshikdan kirdi, turgan/o'tib ketgan mashina — xabar yo'q",
          sent[-1] == ("in", None) and len(sent) == 3, str(sent))
    await st.set("door", {"line": [[0.4, 0.55], [0.4, 0.95]], "inside": -1, "region": [0.0, 0.5, 1.0, 0.5]})
    n1 = len(sent)
    ff.evs = [ev(9, [(0.1, 0.3), (0.7, 0.3)]),                  # 1-kamerada (yuqori linza) eshik x'idan o'tdi
              ev(10, [(0.1, 0.75), (0.7, 0.75)])]               # 2-kamerada eshikdan o'tdi
    await asyncio.sleep(2.5)
    check("1-kamera e'tiborsiz: faqat 2-kameradagi o'tish xabar qilinadi", sent[n1:] == [("in", None)], str(sent[n1:]))
    await st.set("door", door)
    from app.presence import caption as _cap
    check("mashina xabari matni", "Mashina</b> kirdi" in _cap("in", None, now, "car"))
    await st.set("door", {})
    n0 = len(sent)
    ff.evs = [ev(5, [(0.1, 0.6), (0.2, 0.6)], "Vali"), ev(8, [(0.3, 0.6), (0.9, 0.6)])]
    await asyncio.sleep(2.5)
    check("kuzatuvchi: eshik yo'q — ko'chadagi odamlar haqida xabar YO'Q, faqat bitta eslatma",
          len(sent) == n0 and reminded == [1], f"{sent[n0:]} eslatma={len(reminded)}")
    await w.stop()

    from datetime import date as _d
    from app.door_bot import parse_range
    from app.doorgeo import crossing_index
    check("/tekshir: vaqt oralig'i ajratiladi",
          parse_range("21.12 14:08 14:10", _d(2026, 12, 20)) == (_d(2026, 12, 21), (14, 8, 0), (14, 10, 0)))
    from app.door_bot import range_minutes
    check("/video 14:43 14:45: oraliq daqiqasi", range_minutes((14, 43, 0), (14, 45, 0)) == 2)
    check("/tekshir: o'tish vaqti — chiziqdan o'tgan nuqta",
          crossing_index([[0.4, 0.2], [0.4, 0.9]], [(0.1, 0.5), (0.2, 0.5), (0.3, 0.5), (0.5, 0.5)]) == 3)

    # eshik langari: kamera burilsa eshik chizig'i manzara bilan birga ko'chadi
    from app.doorwatch import lens_rect, locate, make_ref
    rng = np.random.default_rng(7)
    scene = cv2.GaussianBlur((rng.random((540, 960, 3)) * 255).astype(np.uint8), (0, 0), 2)
    for _ in range(60):
        c = tuple(int(v) for v in rng.integers(0, 255, 3))
        x, y = int(rng.integers(0, 900)), int(rng.integers(0, 500))
        cv2.rectangle(scene, (x, y), (x + int(rng.integers(20, 120)), y + int(rng.integers(20, 120))), c, -1)
    dline = [[0.40, 0.40], [0.55, 0.70]]
    ref = make_ref(scene, dline)
    M = cv2.getRotationMatrix2D((480, 270), 2.5, 1.0)
    M[0, 2] += -70
    M[1, 2] += 25
    moved = cv2.warpAffine(scene, M, (960, 540), borderMode=cv2.BORDER_REFLECT)
    got, n, _ = locate(ref, moved)
    exp = cv2.transform(np.float32([[x * 960, y * 540] for x, y in dline]).reshape(-1, 1, 2), M).reshape(-1, 2)
    errm = max(abs(got[i][0] - exp[i][0] / 960) + abs(got[i][1] - exp[i][1] / 540) for i in range(2)) if got else 1
    check("eshik langari: kamera burilsa eshik chizig'i to'g'ri ko'chadi", errm < 0.005, f"xato {errm:.4f}, {n} belgi")
    other = cv2.GaussianBlur((rng.random((540, 960, 3)) * 255).astype(np.uint8), (0, 0), 2)
    check("eshik langari: boshqa manzarada eshik 'topilmadi'", locate(ref, other)[0] is None)
    check("eshik langari: ikki linzali kadrda faqat eshik turgan linza",
          lens_rect(1920, 2160, [[0.5, 0.7], [0.6, 0.9]]) == (0.0, 0.5, 1.0, 0.5))

    # kamera bir vaqtda bitta login'ni ushlaydi: SD so'rovi jonli efirni uzmasligi kerak
    os.environ.update({"BOT_TOKEN": TOKEN, "ALLOWED_USER_IDS": str(OWNER), "FAKE_CAMERA": "h264",
                       "FAKE_SINGLE_LOGIN": "1", "V380_WATCHDOG_SEC": "6"})
    try:
        from app.sd import SDService
        hub = CameraHub(Settings.from_env())
        hub.acquire()
        await asyncio.sleep(4)
        sdv = SDService(hub)
        recs = await asyncio.to_thread(sdv.list_day, date.today())
        clip = await asyncio.to_thread(sdv.clip, recs[0], recs[0].start, 3)
        f1 = hub._stream.stats.frames
        await asyncio.sleep(8)
        stt = hub._stream.stats
        check("bitta login: SD ishlaydi va jonli efir uzilmaydi", bool(clip) and stt.frames - f1 > 60
              and stt.reconnects == 0, f"{stt.frames - f1} kadr, qayta ulanish {stt.reconnects}")
        jpg1 = await hub.snapshot()
        await asyncio.sleep(2)
        check("/rasm: eskirgan kadr keshda qolmaydi (har safar yangi kadr)", jpg1 is not None and hub._jpeg is None)
        hub.close()
    finally:
        os.environ.pop("FAKE_SINGLE_LOGIN", None)
        os.environ.pop("V380_WATCHDOG_SEC", None)

    # veb: Frigate oqimi va /api/door
    os.environ.update({"BOT_TOKEN": TOKEN, "ALLOWED_USER_IDS": str(OWNER), "FAKE_CAMERA": "h264",
                       "FRIGATE_TOKEN": "maxfiy-123"})
    s = Settings.from_env()
    hub = CameraHub(s)
    client = TestClient(TestServer(build_app(s, hub, None, st)))
    await client.start_server()
    H = {"X-Init-Data": sign_init_data({"id": OWNER, "first_name": "Ega"}, TOKEN)}
    try:
        check("Frigate oqimi: tokensiz -> 403", (await client.get("/frigate/stream.ts")).status == 403)
        r = await client.get("/frigate/stream.ts?token=maxfiy-123")
        head = await asyncio.wait_for(r.content.read(188 * 20), 40)
        check("Frigate oqimi: token bilan MPEG-TS keladi", r.status == 200 and head[:1] == b"\x47", f"{len(head)} bayt")
        r.close()
        check("/api/door: imzosiz -> 403", (await client.get("/api/door")).status == 403)
        r = await client.post("/api/door", headers=H, json={"line": [[0.5, 0.2], [0.5, 0.9]], "inside": 1, "aspect": 1.5})
        d = st.get("door")
        check("/api/door: qo'lda chizilgan eshik saqlandi", r.status == 200 and d["line"][0] == [0.5, 0.2]
              and d["confirmed"] and d["source"] == "manual")
        r = await client.post("/api/door", headers=H, json={"line": [[0.5, 0.6], [0.5, 0.9]], "inside": 1,
                                                              "aspect": 0.889, "region": [0, 0.5, 1, 0.5]})
        check("/api/door: eshik linzasi (2-kamera) saqlanadi", r.status == 200 and st.get("door")["region"] == [0, 0.5, 1, 0.5])
        r = await client.post("/api/door", headers=H, json={"line": [[0.5, 0.2], [0.5, 0.2]], "inside": 1})
        check("/api/door: noto'g'ri chiziq rad etildi", r.status == 400)
    finally:
        os.environ.pop("FRIGATE_TOKEN", None)
        await client.close()
        hub.close()


if __name__ == "__main__":
    only = sys.argv[1:] or ["unit", "proto", "h264", "hevc", "web", "presence"]
    "unit" in only and unit()
    "proto" in only and protocol_tests()
    "h264" in only and stream_tests("h264")
    "hevc" in only and stream_tests("hevc")
    "web" in only and asyncio.run(web_tests())
    "presence" in only and asyncio.run(presence_tests())
    bad = [n for n, ok in results if not ok]
    print(f"\nNATIJA: {len(results) - len(bad)}/{len(results)} o'tdi")
    for n in bad:
        print("  FAIL:", n)
    sys.exit(1 if bad else 0)

"""Kim uyga kirdi/chiqdi: Frigate voqealarini kuzatib, botga rasm bilan xabar yuborish.

Frigate odamni topadi, yuzini taniydi (sub_label) va harakat izini (path_data) beradi.
Bu yerda iz eshik chizig'i bilan solishtiriladi (doorgeo) va adminlarga yuboriladi:
  🏠 Ali uyga kirdi / 🚶 Ali uydan chiqdi / ⚠️ Begona odam uyga kirdi
Begona odamni "👤 Bu kim?" tugmasi bilan nomlash mumkin — yuz Frigate kutubxonasiga
qo'shiladi va keyingi safar taniladi.
"""

import asyncio
import logging
import math
import os
import time
from datetime import datetime
from typing import Any, Dict, List, Optional

import aiohttp

from .doorgeo import passages

log = logging.getLogger("presence")

try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("TIMEZONE", "Asia/Tashkent"))
except Exception:                                  # pragma: no cover
    TZ = None

POLL_SEC = 2.0
FACE_WAIT_SEC = 6.0        # eshikdan o'tgach yuz tanilishini shuncha kutamiz
CROSS_COOLDOWN = 25        # bir xil "Ali kirdi" xabari takrorlanmasin (bir nechta voqea bo'lsa)
REMIND_SEC = 12 * 3600     # eshik sozlanmagan bo'lsa — eslatma (ko'chadagi odamlar haqida xabar YO'Q)

# Kuzatiladigan obyektlar (Frigate yorliqlari) va xabardagi nomi
LABELS = {"person": "Odam", "car": "Mashina", "truck": "Yuk mashinasi", "bus": "Avtobus",
          "motorcycle": "Mototsikl", "bicycle": "Velosiped"}
VEHICLE_ICON = {"car": "🚗", "truck": "🚚", "bus": "🚌", "motorcycle": "🏍", "bicycle": "🚲"}


def fmt_time(ts: float) -> str:
    dt = datetime.fromtimestamp(ts, TZ) if TZ else datetime.fromtimestamp(ts)
    return dt.strftime("%H:%M")


def face_name(ev: dict) -> Optional[str]:
    if ev.get("label", "person") != "person":
        return None
    sl = ev.get("sub_label")
    if isinstance(sl, (list, tuple)):
        sl = sl[0] if sl else None
    if not sl or str(sl).lower() in ("unknown", "none"):
        return None
    return str(sl)


def event_passages(ev, door):
    """data.box — Frigate tanlagan surat, izning oxirgi nuqtasi emas."""
    pts, times = [], []
    for sample in (ev.get("data") or {}).get("path_data") or ():
        try:
            (x, y), ts = sample
            x, y, ts = float(x), float(y), float(ts)
        except (ValueError, TypeError):
            continue
        if 0 <= x <= 1 and 0 <= y <= 1 and math.isfinite(ts):
            pts.append((x, y))
            times.append(ts)
    return [(kind, times[i], inferred) for kind, i, inferred in
            passages(door, pts, label=ev.get("label", "person"), ended=bool(ev.get("end_time")), times=times)]


class Frigate:
    """Frigate'ning ichki API'si (port 5000, Railway ichki tarmog'ida)."""

    def __init__(self, base: str):
        self.base = base.rstrip("/")
        self._s: Optional[aiohttp.ClientSession] = None

    @property
    def s(self) -> aiohttp.ClientSession:
        if self._s is None or self._s.closed:
            self._s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
        return self._s

    async def close(self):
        if self._s and not self._s.closed:
            await self._s.close()

    async def _json(self, method, path, **kw):
        async with self.s.request(method, self.base + "/api" + path, **kw) as r:
            data = await r.json(content_type=None)
            if r.status >= 400:
                raise RuntimeError(f"Frigate {path}: {r.status} {data}")
            return data

    async def _bytes(self, path, **kw) -> Optional[bytes]:
        async with self.s.get(self.base + "/api" + path, **kw) as r:
            return await r.read() if r.status == 200 else None

    async def events(self, after: float, limit: int = 100, before: Optional[float] = None) -> List[dict]:
        params = {"labels": ",".join(LABELS), "after": str(after), "limit": str(limit), "include_thumbnails": "0"}
        if before:
            params["before"] = str(before)
        return await self._json("GET", "/events", params=params)

    async def recording_clip(self, camera: str, start: float, end: float) -> Optional[bytes]:
        """Frigate yozuvidan [start, end] oralig'i (UTC epoch) MP4 bo'lib."""
        return await self._bytes(f"/{camera}/start/{int(start)}/end/{int(end)}/clip.mp4")

    async def segments(self, camera, start, end):
        """Frigate faqat saqlangan bo'laklarni MP4 ga ulaydi, oradagi bo'sh vaqtni tashlaydi."""
        return await self._json("GET", f"/{camera}/recordings",
                                params={"after": str(start), "before": str(end)})

    async def event(self, eid: str) -> dict:
        return await self._json("GET", f"/events/{eid}")

    async def snapshot(self, eid: str) -> Optional[bytes]:
        return await self._bytes(f"/events/{eid}/snapshot.jpg", params={"bbox": "1", "quality": "85"})

    async def clip(self, eid: str, wait: float = 0) -> Optional[bytes]:
        """Voqea videosi. Yozuv bo'laklari ~10–30 s da yakunlanadi — kerak bo'lsa kutib qayta so'raydi."""
        deadline = time.time() + wait
        while True:
            data = await self._bytes(f"/events/{eid}/clip.mp4")
            if data or time.time() >= deadline:
                return data
            await asyncio.sleep(8)

    async def faces(self) -> Dict[str, List[str]]:
        return await self._json("GET", "/faces")

    async def create_face(self, name: str):
        try:
            await self._json("POST", f"/faces/{name}/create")
        except RuntimeError:
            pass                                    # allaqachon bor

    async def train_from_event(self, name: str, eid: str) -> bool:
        """Voqeadagi yuzni shu ismga o'rgatadi. Bosqichlar:
        1) Frigate saqlagan yuz bo'laklari (faces/train) — eng ishonchli;
        2) voqeadagi yuz ramkasi (attributes) bo'yicha kesish;
        3) voqea rasmidan yuzni qidirib ro'yxatga olish.
        Papka faqat muvaffaqiyatli bo'lsa yaratiladi (Frigate o'zi yaratadi)."""
        files = (await self.faces()).get("train", [])
        mine = sorted((f for f in files if f.startswith(eid + "-")), reverse=True)
        ok = False
        for f in mine[:3]:                           # bir nechta eng yangi bo'lak — barqarorroq tanish
            try:
                await self._json("POST", f"/faces/train/{name}/classify", json={"training_file": f})
                ok = True
            except RuntimeError as e:
                log.info("yuz bo'lagi o'tkazilmadi: %s", e)
        if ok:
            return True
        try:
            ev = await self.event(eid)
            if any(a.get("label") == "face" for a in (ev.get("data") or {}).get("attributes") or []):
                await self._json("POST", f"/faces/train/{name}/classify", json={"event_id": eid})
                return True
        except RuntimeError as e:
            log.info("yuz ramkasidan o'rgatilmadi: %s", e)
        jpg = await self._bytes(f"/events/{eid}/snapshot.jpg", params={"bbox": "0", "crop": "1", "quality": "95"})
        return bool(jpg) and await self.register_image(name, jpg)

    async def register_image(self, name: str, jpg: bytes) -> bool:
        form = aiohttp.FormData()
        form.add_field("file", jpg, filename="face.jpg", content_type="image/jpeg")
        try:
            r = await self._json("POST", f"/faces/{name}/register", data=form)
            return bool(r.get("success"))
        except RuntimeError as e:
            log.info("yuz qo'shilmadi: %s", e)
            return False

    async def set_sub_label(self, eid: str, name: str):
        try:
            await self._json("POST", f"/events/{eid}/sub_label", json={"subLabel": name, "subLabelScore": 1.0})
        except RuntimeError as e:
            log.info("sub_label qo'yilmadi: %s", e)


class PresenceWatcher:
    def __init__(self, frigate: Frigate, store, send, remind=None):
        """send(kind, ev, name, jpg) -> korutina: xabarni adminlarga yuboradi.
        remind() -> korutina: eshik sozlanmaganini eslatadi (12 soatda bir marta)."""
        self.f, self.store, self.send, self.remind = frigate, store, send, remind
        self._reminded = 0.0
        self.seen: Dict[str, Dict[str, Any]] = {}
        self.recent = []
        self.last_sent: Dict[tuple, float] = {}
        self._task: Optional[asyncio.Task] = None
        self._fail_logged = 0.0
        self.ok = False

    def start(self):
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()
        await self.f.close()

    @property
    def door(self) -> Optional[dict]:
        d = self.store.get("door")
        return d if d and d.get("line") else None

    async def _run(self):
        after = time.time() - 600
        first = True
        while True:
            try:
                evs = await self.f.events(after)
                self.ok = True
                now = time.time()
                for ev in sorted(evs, key=lambda e: e.get("start_time", 0)):
                    if first and ev.get("end_time"):  # ishga tushishdagi eski voqealar haqida xabar bermaymiz
                        self.seen[ev["id"]] = {"done": True, "t": now}
                        continue
                    await self._handle(ev, now)
                first = False
                after = now - 600                     # davom etayotgan voqealar ham ko'rinsin
                for k in [k for k, v in self.seen.items() if now - v["t"] > 3600]:
                    del self.seen[k]
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self.ok = False
                if time.time() - self._fail_logged > 300:
                    log.warning("Frigate bilan aloqa yo'q: %s", e)
                    self._fail_logged = time.time()
            await asyncio.sleep(POLL_SEC)

    def _cool(self, key, sec) -> bool:
        now = time.time()
        if now - self.last_sent.get(key, 0) < sec:
            return False
        self.last_sent[key] = now
        return True

    async def _handle(self, ev: dict, now: float):
        eid = ev["id"]
        st = self.seen.setdefault(eid, {"done": False, "pending": {}, "sent": set()})
        st["t"] = now
        if st["done"]:
            return
        ended = bool(ev.get("end_time"))
        name = face_name(ev)
        label = ev.get("label", "person")
        door = self.door
        if not door or door.get("visible") is False:
            st["done"] = True
            if not door and self.remind and now - self._reminded > REMIND_SEC:
                self._reminded = now
                await self.remind()
            return

        for kind, ts, inferred in event_passages(ev, door):
            key = (ts, kind)
            if key in st["sent"]:
                continue
            since = st["pending"].setdefault(key, now)
            if label == "person" and not name and not ended and now - since < FACE_WAIT_SEC:
                continue
            st["sent"].add(key)
            # Ikki nomalum odamni 25 sekundga bitta deb olmaslik kerak.
            if name and not self._cool((label, name, kind), CROSS_COOLDOWN):
                continue
            if label == "person" and self.duplicate(kind, ts, "frigate"):
                continue
            await self._notify(kind, dict(ev, crossing_time=ts, inferred=inferred), name)
        st["done"] = ended

    def duplicate(self, kind, ts, source):
        """Bir o'tishni Frigate va mahalliy tahlil ikkalasi ham ko'rgan bo'lishi mumkin."""
        self.recent = [r for r in self.recent if r[1] >= time.time() - 90]
        for record in self.recent:
            if record[0] == kind and record[2] != source and abs(record[1] - ts) <= 8:
                self.recent.remove(record)
                return True
        self.recent.append((kind, ts, source))
        return False

    async def _notify(self, kind: str, ev: dict, name: Optional[str]):
        if name and kind in ("in", "out"):
            pres = dict(self.store.get("presence", {}))
            pres[name] = {"state": kind, "at": ev.get("crossing_time") or time.time()}
            await self.store.set("presence", pres)
        jpg = None
        try:
            jpg = await self.f.snapshot(ev["id"])
        except Exception as e:
            log.info("rasm olinmadi: %s", e)
        log.info("xabar: %s %s (%s)", kind, name or "begona", ev["id"])
        await self.send(kind, ev, name, jpg)


def caption(kind: str, name: Optional[str], ts: float, label: str = "person") -> str:
    t = fmt_time(ts)
    verb = {"in": "kirdi", "out": "chiqdi"}.get(kind, "ko'rindi")
    if label != "person":
        what = LABELS.get(label, label.capitalize())
        return f"{VEHICLE_ICON.get(label, '🚗')} <b>{what}</b> {verb}\n🕑 {t}"
    who = f"<b>{name}</b>" if name else "<b>Begona odam</b>"
    if kind == "in":
        return (f"🏠 {who} uyga kirdi" if name else f"⚠️ {who} uyga kirdi") + f"\n🕑 {t}"
    if kind == "out":
        return (f"🚶 {who} uydan chiqdi" if name else f"⚠️ {who} uydan chiqdi") + f"\n🕑 {t}"
    return (f"👤 {who} ko'rindi" if name else f"⚠️ {who} ko'rindi") + f"\n🕑 {t}"

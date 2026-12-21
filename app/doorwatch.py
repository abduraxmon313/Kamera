"""Eshik langari: kamera burilsa (PTZ) yoki qimirlasa ham eshik joyini unutmaslik.

Eshik saqlanganda o'sha paytdagi kadr (namuna) va undagi eshik chizig'i eslab qolinadi.
Keyin vaqti-vaqti bilan (va kamera burilgandan keyin) hozirgi kadr namuna bilan ko'rinish
belgilari bo'yicha solishtiriladi (ORB + RANSAC; odam/mashina kabi harakatlanuvchilar chetda
qoladi), kamera qancha siljigani topiladi va eshik chizig'i ham shuncha suriladi.

- Ikki linzali kamerada faqat eshik turgan linza solishtiriladi (ikkinchisi boshqacha harakatlanadi).
- Kechasi (IQ rejim) tasvir o'zgaradi: kamera burilmagan bo'lsa, eshik joyida qoldiriladi va
  bu kadr qo'shimcha namuna sifatida eslab qolinadi (4 tagacha) — keyingi safar mos keladi.
- Kamera burilgandan keyin eshik topilmasa — "ko'rinmayapti" deb belgilanadi (kirdi/chiqdi
  xabarlari to'xtaydi) va foydalanuvchiga aytiladi; kamera qaytsa, eshik yana topiladi.
"""

import asyncio
import base64
import logging
import time
from typing import List, Optional, Tuple

import cv2
import numpy as np

log = logging.getLogger("doorwatch")

REF_W = 960                 # namuna kadr eni (piksel)
MAX_REFS = 4
CHECK_SEC = 120
MIN_INLIERS = 18


def lens_rect(w: int, h: int, line) -> Tuple[float, float, float, float]:
    """Eshik turgan linza (normallashtirilgan x, y, eni, bo'yi). Bitta linza bo'lsa — butun kadr."""
    mx, my = (line[0][0] + line[1][0]) / 2, (line[0][1] + line[1][1]) / 2
    r = h / w
    if 0.95 <= r <= 1.3:                                  # ustma-ust ikki linza (masalan 1920x2160)
        return (0.0, 0.0, 1.0, 0.5) if my < 0.5 else (0.0, 0.5, 1.0, 0.5)
    if 3.2 <= w / h <= 4.2:                               # yonma-yon ikki linza
        return (0.0, 0.0, 0.5, 1.0) if mx < 0.5 else (0.5, 0.0, 0.5, 1.0)
    return (0.0, 0.0, 1.0, 1.0)


def _gray(img):
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    return cv2.createCLAHE(2.0, (8, 8)).apply(g)


def _resize(img):
    h, w = img.shape[:2]
    if w == REF_W:
        return img
    return cv2.resize(img, (REF_W, int(round(h * REF_W / w))), interpolation=cv2.INTER_AREA)


def is_ir(bgr) -> bool:
    """Kechki infraqizil rejim: tasvir deyarli rangsiz bo'ladi."""
    small = cv2.resize(bgr, (160, 90))
    return float(cv2.cvtColor(small, cv2.COLOR_BGR2HSV)[:, :, 1].mean()) < 18


def make_ref(bgr, line) -> dict:
    img = _resize(bgr)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return {"jpg": base64.b64encode(buf.tobytes()).decode(), "line": [list(map(float, p)) for p in line],
            "size": [img.shape[1], img.shape[0]], "at": time.time(), "ir": is_ir(img)}


def _decode_ref(ref):
    return cv2.imdecode(np.frombuffer(base64.b64decode(ref["jpg"]), np.uint8), cv2.IMREAD_COLOR)


def locate(ref: dict, cur_bgr) -> Tuple[Optional[list], int, float]:
    """Namunadagi eshik chizig'ini hozirgi kadrga o'tkazadi.
    -> (yangi_chiziq | None, mos belgilar soni, siljish [kadr eniga nisbatan])."""
    R = _decode_ref(ref)
    C = _resize(cur_bgr)
    if R is None or C is None or R.shape[:2] != C.shape[:2]:
        return None, 0, 0.0
    h, w = R.shape[:2]
    lx, ly, lw, lh = lens_rect(w, h, ref["line"])
    x0, y0, x1, y1 = int(lx * w), int(ly * h), int((lx + lw) * w), int((ly + lh) * h)
    a, b = _gray(R[y0:y1, x0:x1]), _gray(C[y0:y1, x0:x1])
    orb = cv2.ORB_create(2000, fastThreshold=10)
    ka, da = orb.detectAndCompute(a, None)
    kb, db = orb.detectAndCompute(b, None)
    if da is None or db is None or len(ka) < 30 or len(kb) < 30:
        return None, 0, 0.0
    good = []
    for m in cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2):
        if len(m) == 2 and m[0].distance < 0.78 * m[1].distance:
            good.append(m[0])
    if len(good) < MIN_INLIERS:
        return None, len(good), 0.0
    pa = np.float32([ka[m.queryIdx].pt for m in good])
    pb = np.float32([kb[m.trainIdx].pt for m in good])
    M, inl = cv2.estimateAffinePartial2D(pa, pb, method=cv2.RANSAC, ransacReprojThreshold=4.0, maxIters=3000)
    n = int(inl.sum()) if inl is not None else 0
    if M is None or n < MIN_INLIERS or n < 0.25 * len(good):
        return None, n, 0.0
    scale = float(np.hypot(M[0, 0], M[1, 0]))
    if not 0.7 < scale < 1.4:                             # aqlga sig'maydigan kattalashish — xato moslik
        return None, n, 0.0
    pts = np.float32([[p[0] * w - x0, p[1] * h - y0] for p in ref["line"]]).reshape(-1, 1, 2)
    out = cv2.transform(pts, M).reshape(-1, 2)
    new = [[float((x + x0) / w), float((y + y0) / h)] for x, y in out]
    shift = float(np.mean([np.hypot(new[i][0] - ref["line"][i][0], new[i][1] - ref["line"][i][1]) for i in range(2)]))
    return new, n, shift


def in_view(line, rect) -> bool:
    lx, ly, lw, lh = rect
    inside = [lx - 0.02 <= p[0] <= lx + lw + 0.02 and ly - 0.02 <= p[1] <= ly + lh + 0.02 for p in line]
    return any(inside) and all(-0.2 <= v <= 1.2 for p in line for v in p)


def best_match(refs: List[dict], cur_bgr):
    """Barcha namunalar ichidan eng ko'p mos kelganini tanlaydi."""
    best = (None, 0, 0.0, None)
    for r in refs:
        line, n, shift = locate(r, cur_bgr)
        if line is not None and n > best[1]:
            best = (line, n, shift, r)
    return best


class DoorWatch:
    """Eshik joyini kuzatadi. hub.snapshot() dan kadr oladi, natijani store'dagi "door" ga yozadi."""

    def __init__(self, hub, store, notify=None):
        self.hub, self.store, self.notify = hub, store, notify
        self.last_ptz = 0.0
        self.last_good = 0.0
        self.fails = 0
        self._task = None
        self._kick = asyncio.Event()
        self._busy = asyncio.Lock()

    def start(self):
        self.loop = asyncio.get_running_loop()
        self._task = asyncio.create_task(self._run())

    async def stop(self):
        if self._task:
            self._task.cancel()

    def ptz_moved(self):
        """Kamera burildi (PTZ to'xtadi) — bir necha soniyadan keyin eshikni qayta qidiramiz."""
        self.last_ptz = time.time()
        loop = getattr(self, "loop", None)
        if loop:                                             # boshqa thread'dan chaqirilishi mumkin
            loop.call_soon_threadsafe(lambda: loop.call_later(5, self._kick.set))

    async def _frame(self):
        if getattr(self.hub, "_stream", None) is None:      # kamerani faqat shu uchun uyg'otmaymiz
            return None
        jpg = await self.hub.snapshot(timeout=20)
        if not jpg:
            return None
        return cv2.imdecode(np.frombuffer(jpg, np.uint8), cv2.IMREAD_COLOR)

    async def set_reference(self, line, frame=None):
        """Eshik saqlandi: hozirgi kadrni namuna qilib eslab qolamiz (eski namunalar o'chadi)."""
        async with self._busy:
            if frame is None:
                frame = await self._frame()
            if frame is None:
                log.info("eshik namunasi olinmadi (kamera oqimi yo'q) — keyingi tekshiruvda olinadi")
                await self.store.set("door_refs", [])
                return False
            await self.store.set("door_refs", [make_ref(frame, line)])
            self.last_good = time.time()
            log.info("eshik namunasi saqlandi")
            return True

    async def check(self):
        async with self._busy:
            door = dict(self.store.get("door") or {})
            if not door.get("line"):
                return
            frame = await self._frame()
            if frame is None:
                return
            refs = list(self.store.get("door_refs") or [])
            if not refs:                                     # namuna yo'q — hozirgi holatni namuna qilamiz
                await self.store.set("door_refs", [make_ref(frame, door["line"])])
                self.last_good = time.time()
                return
            line, n, shift, ref = await asyncio.to_thread(best_match, refs, frame)
            h, w = frame.shape[:2]
            moved_recently = self.last_ptz > self.last_good
            was_visible = door.get("visible", True)
            if line is not None:
                self.last_good = time.time()
                self.fails = 0
                visible = in_view(line, lens_rect(w, h, line))
                if shift > 0.004 or visible != was_visible:
                    log.info("eshik joyi yangilandi: siljish %.3f, mos belgilar %d", shift, n)
                    door["line"], door["visible"] = line, visible
                    await self.store.set("door", door)
                if visible != was_visible and self.notify:
                    await self.notify(visible)
                return
            if moved_recently:
                # kamera burilgan va eshik topilmadi — kadrdan chiqib ketgan
                if was_visible:
                    door["visible"] = False
                    await self.store.set("door", door)
                    log.info("kamera burildi, eshik topilmadi (mos belgilar %d)", n)
                    if self.notify:
                        await self.notify(False)
                return
            ir = is_ir(frame)
            if was_visible and not any(bool(r.get("ir")) == ir for r in refs):
                # Bot kamerani burmagan, faqat yorug'lik rejimi o'zgargan (kunduz <-> kechki IQ):
                # eshik joyida, shu kadrni yangi rejim namunasi sifatida eslab qolamiz.
                refs.append(make_ref(frame, door["line"]))
                refs = [refs[0]] + refs[1:][-(MAX_REFS - 1):]
                await self.store.set("door_refs", refs)
                log.info("yangi yorug'lik rejimi namunasi qo'shildi (IQ=%s, jami %d)", ir, len(refs))
                return
            # Yorug'lik o'sha, lekin tasvir mos kelmayapti — kamerani boshqa joydan (masalan V380 Pro'dan)
            # burishgan bo'lishi mumkin. 2 marta ketma-ket bo'lsa — eshik ko'rinmayapti deymiz.
            self.fails += 1
            if self.fails >= 2 and was_visible:
                door["visible"] = False
                await self.store.set("door", door)
                log.info("eshik topilmadi (%d marta ketma-ket) — kamera surilgan bo'lishi mumkin", self.fails)
                if self.notify:
                    await self.notify(False)

    async def _run(self):
        await asyncio.sleep(10)
        while True:
            try:
                await asyncio.wait_for(self._kick.wait(), CHECK_SEC)
            except asyncio.TimeoutError:
                pass
            self._kick.clear()
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("eshik tekshiruvi xatosi")

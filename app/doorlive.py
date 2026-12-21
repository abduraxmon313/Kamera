"""Chetdagi eshik uchun Frigate qisqa izni o'tkazib yuborganda zaxira kuzatuv."""

import asyncio
import logging
import time

import av
import cv2

from .doorgeo import edge_side, signed_dist
from .doorlearn import PersonDetector, Tracker, analysis_frame, detect_lens, lens_crop

log = logging.getLogger("doorlive")


class LiveDoor:
    """Tayyor oqimdagi oxirgi kadr. Yangi login ham, yangi SIM oqimi ham ochilmaydi."""

    def __init__(self, hub, watcher):
        self.hub = hub
        self.watcher = watcher
        self.detector = None
        self.resize = av.video.reformatter.VideoReformatter()
        self.last_frame = 0.0
        self.reset()

    def reset(self):
        self.door = None
        self.tracker = Tracker()
        self.previous = None
        self.photos = {}
        self.reported = {}
        self.pending = []

    def analyze(self, ts, raw, door):
        if self.detector is None:
            self.detector = PersonDetector()
        frame = analysis_frame(raw, self.resize)
        lens, _ = lens_crop(frame, door)
        gray = cv2.cvtColor(cv2.resize(lens, (128, 128), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        # Tinch paytda detektorni ishlatmaymiz. Sekin harakat ham to'planishi
        # uchun fonni faqat haqiqiy tahlildan keyin yangilaymiz.
        if self.previous is not None and not self.tracker.active:
            if (cv2.absdiff(gray, self.previous) > 18).sum() < 12:
                return
        self.previous = gray
        people = [d for d in detect_lens(frame, self.detector, door) if d[5] == "person"]
        done = self.tracker.update(ts, people)
        for tr in self.tracker.active:
            if tr.pts[-1][0] != ts:
                continue
            _, x, y = tr.pts[-1]
            dist = abs(signed_dist(door["line"], (x, y), door.get("aspect", 1.0)))
            if dist < self.photos.get(id(tr), (0.25, None))[0]:
                jpg = cv2.imencode(".jpg", lens, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()
                self.photos[id(tr)] = (dist, jpg)
            self.collect(tr, door, ended=False)
            # Eski nuqtalarni yangi iz bilan sun'iy bog'lamaymiz.
            if len(tr.pts) > 300:
                del tr.pts[:-250]
                del tr.boxes[:-250]
                self.reported[id(tr)] = {v for v in self.reported.get(id(tr), set()) if v[1] >= tr.pts[0][0]}
        for tr in done:
            self.collect(tr, door, ended=True)
            self.photos.pop(id(tr), None)
            self.reported.pop(id(tr), None)

    def collect(self, tr, door, ended):
        _, jpg = self.photos.get(id(tr), (0, None))
        if len(tr.pts) < 3 or not jpg:
            return
        seen = self.reported.setdefault(id(tr), set())
        for kind, i, inferred in tr.passages(door, ended):
            key = (kind, tr.pts[i][0])
            if key not in seen:
                self.pending.append((*key, inferred, jpg))
                seen.add(key)

    async def flush(self, now):
        for item in list(self.pending):
            kind, ts, inferred, jpg = item
            if now - ts < 10:  # Avval Frigate yuz va video bilan xabar bera olsin.
                continue
            self.pending.remove(item)
            if not self.watcher.duplicate(kind, ts, "local"):
                ev = {"label": "person", "crossing_time": ts, "inferred": inferred}
                await self.watcher.send(kind, ev, None, jpg)
                log.info("mahalliy kuzatuv: %s, taxmin=%s", kind, inferred)

    async def run(self):
        try:
            while True:
                door = self.watcher.door
                if not door or door.get("visible") is False or not edge_side(door):
                    self.hub.door_monitor = False
                    self.hub.door_frame = None
                    self.reset()
                    await asyncio.sleep(1)
                    continue
                self.hub.door_monitor = True
                sample = self.hub.door_frame
                now = time.time()
                if self.door != door:
                    self.reset()
                    self.door = door
                try:
                    if sample and now - sample[0] < 1 and sample[0] > self.last_frame:
                        if sample[0] - self.last_frame > 1.2:
                            self.tracker = Tracker()
                            self.photos.clear()
                            self.reported.clear()
                            self.previous = None
                        await asyncio.to_thread(self.analyze, *sample, door)
                        self.last_frame = sample[0]
                    if self.watcher.door == door:
                        await self.flush(now)
                except Exception:
                    log.exception("mahalliy eshik tahlilida xato")
                    await asyncio.sleep(10)
                await asyncio.sleep(max(0.02, 0.2 - (time.time() - now)))
        finally:
            self.hub.door_monitor = False
            self.hub.door_frame = None

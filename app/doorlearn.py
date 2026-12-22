"""Eshik va kirish yo'nalishini SD-karta yozuvlaridan o'rganish.

1) SD-kartadagi "Harakat" yozuvlari yuklab olinadi;
2) har birida odamlar topiladi (NanoDet, OpenCV Zoo, Apache-2.0) va izlari kuzatiladi;
3) izlar boshlanadigan/tugaydigan joylar eng zich to'plangan nuqta — eshik;
   eshik yonidan odamlar qaysi tomonga yursa, chiziq shunga perpendikulyar qo'yiladi;
4) natija rasm bilan foydalanuvchiga ko'rsatiladi, u "to'g'ri / noto'g'ri" deydi.

Koordinatalar normallashtirilgan (0..1), nuqta — odamning oyog'i ostida (Frigate kabi).
"""

import logging
import math
import os
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import av
import cv2
import numpy as np

from .doorgeo import crossing, signed_dist, second_lens, passages, edge_side

log = logging.getLogger("doorlearn")
MODEL = os.path.join(os.path.dirname(__file__), "models", "nanodet_2022nov.onnx")
# COCO sinflari -> Frigate yorliqlari (yuk mashinasi Frigate modelida ham "car")
CLASSES = {0: "person", 1: "bicycle", 2: "car", 3: "motorcycle", 5: "bus", 7: "car"}


# ---------------------------------------------------------------------------- odam aniqlash
class PersonDetector:
    """NanoDet-Plus (COCO, 416x416): odam va transport vositalari (CLASSES)."""

    SIZE = 416
    REG_MAX = 7

    def __init__(self, path: str = MODEL, threshold: float = 0.28):
        self.net = cv2.dnn.readNet(path)
        self.thr = threshold
        self.mean = np.array([103.53, 116.28, 123.675], np.float32).reshape(1, 1, 3)
        self.std = np.array([57.375, 57.12, 58.395], np.float32).reshape(1, 1, 3)
        self.project = np.arange(self.REG_MAX + 1)
        self._anchors = {}

    def _anc(self, n):
        """n ta katak (k*k) uchun langar nuqtalar; qadam = 416 / k."""
        if n not in self._anchors:
            k = int(round(math.sqrt(n)))
            st = self.SIZE / k
            xv, yv = np.meshgrid(np.arange(k) * st, np.arange(k) * st)
            self._anchors[n] = (st, np.column_stack((xv.flatten() + 0.5 * (st - 1), yv.flatten() + 0.5 * (st - 1))))
        return self._anchors[n]

    def _letterbox(self, img):
        h, w = img.shape[:2]
        S = self.SIZE
        if h > w:
            nh, nw = S, int(S * w / h)
        else:
            nh, nw = int(S * h / w), S
        top, left = (S - nh) // 2, (S - nw) // 2
        out = cv2.copyMakeBorder(cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA),
                                 top, S - nh - top, left, S - nw - left, cv2.BORDER_CONSTANT, value=0)
        return out, (top, left, nh, nw)

    def detect(self, bgr) -> List[tuple]:
        """[(x1, y1, x2, y2, ball, yorliq)] — normallashtirilgan."""
        img, (top, left, nh, nw) = self._letterbox(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
        blob = cv2.dnn.blobFromImage((img.astype(np.float32) - self.mean) / self.std)
        self.net.setInput(blob)
        outs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        outs = [o.squeeze(0) if o.ndim == 3 else o for o in outs]
        cls_by_n = {o.shape[0]: o for o in outs if o.shape[1] != 4 * (self.REG_MAX + 1)}
        reg_by_n = {o.shape[0]: o for o in outs if o.shape[1] == 4 * (self.REG_MAX + 1)}
        boxes, scores, labels = [], [], []
        for n, cls in cls_by_n.items():            # OpenCV versiyasiga qarab chiqishlar tartibi farq qiladi
            reg = reg_by_n.get(n)
            if reg is None:
                continue
            stride, anc = self._anc(n)
            cid = np.argmax(cls, axis=1)
            sc = cls[np.arange(len(cls)), cid]
            keep = (sc > self.thr * 0.8) & np.isin(cid, list(CLASSES))
            if not keep.any():
                continue
            labels.append(cid[keep])
            r = np.exp(reg[keep].reshape(-1, self.REG_MAX + 1))
            d = (r / r.sum(1, keepdims=True)) @ self.project
            d = d.reshape(-1, 4) * stride
            a = anc[keep]
            boxes.append(np.column_stack([a[:, 0] - d[:, 0], a[:, 1] - d[:, 1], a[:, 0] + d[:, 2], a[:, 1] + d[:, 3]]))
            scores.append(sc[keep])
        if not boxes:
            return []
        b, s, lab = np.concatenate(boxes), np.concatenate(scores), np.concatenate(labels)
        idx = cv2.dnn.NMSBoxes(np.column_stack([b[:, :2], b[:, 2:] - b[:, :2]]).tolist(), s.tolist(), self.thr, 0.5)
        out = []
        for i in np.array(idx).flatten():
            x1, y1, x2, y2 = b[i]
            out.append((float(np.clip((x1 - left) / nw, 0, 1)), float(np.clip((y1 - top) / nh, 0, 1)),
                        float(np.clip((x2 - left) / nw, 0, 1)), float(np.clip((y2 - top) / nh, 0, 1)), float(s[i]),
                        CLASSES[int(lab[i])]))
        return out


# ---------------------------------------------------------------------------- kuzatish (iz)
@dataclass
class Track:
    pts: List[Tuple[float, float, float]] = field(default_factory=list)   # (t, x, y) — oyoq ostidagi nuqta
    boxes: List[Tuple[float, float, float, float]] = field(default_factory=list)
    clip: str = ""
    label: str = "person"

    def add(self, t, detection):
        a, b, c, d = detection[:4]
        self.boxes.append((a, b, c, d))
        self.pts.append((t, (a + c) / 2, d))

    def passages(self, door, ended=True):
        return passages(door, self.xy, label=self.label, times=[p[0] for p in self.pts],
                        boxes=self.boxes, ended=ended)

    @property
    def xy(self):
        return [(x, y) for _, x, y in self.pts]

    def length(self, aspect=1.0):
        return sum(math.hypot((b[1] - a[1]) * aspect, b[2] - a[2]) for a, b in zip(self.pts, self.pts[1:]))


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


def lens_crop(frame, door=None):
    """2-linzadan olingan tasvir va uning to'liq kadrdagi koordinatalari."""
    height, width = frame.shape[:2]
    x, y, w, h = second_lens(width / height) or (0, 0, 1, 1)
    # Chetdagi ostonani kvadrat qilib kesish: NanoDet 416x416 ning katta
    # qismi endi bo'sh qora yo'laklarga ketmaydi.
    if door and door.get("line") and edge_side(door):
        (ax, ay), (bx, by) = door["line"]
        side = min(w * width, h * height)
        cw, ch = side / width, side / height
        x = max(x, min(x + w - cw, (ax + bx - cw) / 2))
        y = max(y, min(y + h - ch, (ay + by - ch) / 2))
        w, h = cw, ch
    lens = frame[round(y * height):round((y + h) * height), round(x * width):round((x + w) * width)]
    return lens, (x, y, w, h)


def detect_lens(frame, det, door=None):
    lens, (x, y, w, h) = lens_crop(frame, door)
    return [(x + a * w, y + b * h, x + c * w, y + d * h, score, label)
            for a, b, c, d, score, label in det.detect(lens) if c > a and d > b]


class Tracker:
    """Yozuv va jonli oqim uchun umumiy kuzatuvchi. Vaqt sekundlarda."""

    def __init__(self, clip=""):
        self.clip = clip
        self.active = []

    def update(self, t, dets):
        done = [tr for tr in self.active if t - tr.pts[-1][0] > 1.2]
        self.active = [tr for tr in self.active if t - tr.pts[-1][0] <= 1.2]
        pairs = []
        for k, tr in enumerate(self.active):
            a = tr.boxes[-1]
            pred = a
            if len(tr.pts) >= 2:
                t0, x0, y0 = tr.pts[-2]
                t1, x1, y1 = tr.pts[-1]
                f = min(2.0, (t - t1) / max(0.01, t1 - t0))
                dx, dy = (x1 - x0) * f, (y1 - y0) * f
                pred = (a[0] + dx, a[1] + dy, a[2] + dx, a[3] + dy)
            for i, d in enumerate(dets):
                if d[5] != tr.label:
                    continue
                score = max(_iou(a, d), _iou(pred, d) * 0.9)
                if score > 0.1:
                    pairs.append((score, k, i))
        matched, used = set(), set()
        for _, k, i in sorted(pairs, reverse=True):
            if k in matched or i in used:
                continue
            self.active[k].add(t, dets[i])
            matched.add(k)
            used.add(i)
        for i, d in enumerate(dets):
            if i not in used:
                tr = Track(clip=self.clip, label=d[5])
                tr.add(t, d)
                self.active.append(tr)
        return done


def analysis_frame(raw, resize):
    """MP4 va jonli oqim bir xil o'lcham va rang formatida tahlil qilinadi."""
    width = min(768, raw.width)
    return resize.reformat(raw, width=width, height=round(raw.height * width / raw.width),
                           format="bgr24").to_ndarray()


def track_video(path: str, det: PersonDetector, fps: float = 5.0, max_sec: float = 120.0,
                aspect_out: Optional[list] = None, first_frame: Optional[list] = None, door=None) -> List[Track]:
    tracker = Tracker(path)
    resize = av.video.reformatter.VideoReformatter()
    done = []
    next_t, start = 0.0, None
    with av.open(path) as cap:
        src_fps = float(cap.streams.video[0].average_rate or 15)
        for n, raw in enumerate(cap.decode(video=0)):
            if start is None:
                start = raw.time or 0
                if aspect_out is not None and not aspect_out:
                    aspect_out.append(raw.width / raw.height)
                if first_frame is not None and not first_frame:
                    first_frame.append(raw.to_ndarray(format="bgr24"))
            t = raw.time - start if raw.time is not None else n / src_fps
            if t > max_sec:
                break
            if t + 1e-5 < next_t:
                continue
            next_t = max(next_t + 1 / fps, t)
            frame = analysis_frame(raw, resize)
            done.extend(tracker.update(t, detect_lens(frame, det, door)))
    if start is None:
        raise ValueError("Video kadrlari o'qilmadi")
    return done + tracker.active


# ---------------------------------------------------------------------------- eshikni topish
def only_region(tracks: List[Track], region) -> List[Track]:
    """Izlarni faqat berilgan linza ichidagi nuqtalar bilan qoldiradi (boshqa linza e'tiborsiz)."""
    if not region:
        return tracks
    x, y, w, h = region
    out = []
    for t in tracks:
        keep = [i for i, (_, px, py) in enumerate(t.pts) if x <= px <= x + w and y <= py <= y + h]
        if keep:
            out.append(Track(pts=[t.pts[i] for i in keep], boxes=[t.boxes[i] for i in keep], clip=t.clip,
                             label=t.label))
    return out


def learn_door(tracks: List[Track], aspect: float = 1.0, region=None) -> Optional[dict]:
    """Izlardan eshik chizig'ini taxmin qiladi. Ishonch past bo'lsa ham natija beradi (confidence bilan).
    region — faqat shu linza (masalan ikki linzali kameraning 2-kamerasi) ichida qidiriladi."""
    tracks = only_region(tracks, region)
    good = [t for t in tracks if len(t.pts) >= 4 and t.length(aspect) > 0.08]
    if len(good) < 2:
        return None
    ends = []                                       # (x*aspect, y, track, is_start)
    for t in good:
        for is_start, (x, y) in ((True, t.xy[0]), (False, t.xy[-1])):
            border = min(x, 1 - x, y, 1 - y) < 0.03
            ends.append((x * aspect, y, t, is_start, 0.5 if border else 1.0))
    P = np.array([[e[0], e[1]] for e in ends])
    W = np.array([e[4] for e in ends])
    sigma = 0.07
    dens = [(W * np.exp(-((P - p) ** 2).sum(1) / (2 * sigma ** 2))).sum() for p in P]
    c = P[int(np.argmax(dens))]
    for _ in range(5):                               # mean-shift: zich markazga siljitish
        wts = W * np.exp(-((P - c) ** 2).sum(1) / (2 * sigma ** 2))
        c = (P * wts[:, None]).sum(0) / wts.sum()
    near = [e for e, p in zip(ends, P) if np.hypot(*(p - c)) < 2.2 * sigma]
    tracks_near = {id(e[2]) for e in near}
    conf = len(tracks_near) / len(good)
    # eshikdan "ichkariga" yo'nalish: eshik yonidagi uchidan izning davomiga qarab
    dirs = []
    for e in near:
        xy = e[2].xy
        far = xy[min(len(xy) - 1, max(2, len(xy) // 2))] if e[3] else xy[max(0, min(len(xy) - 3, len(xy) // 2))]
        v = np.array([far[0] * aspect - e[0], far[1] - e[1]])
        if np.hypot(*v) > 0.02:
            dirs.append(v / np.hypot(*v))
    if not dirs:
        return None
    u = np.mean(dirs, 0)
    if np.hypot(*u) < 1e-6:
        return None
    u = u / np.hypot(*u)
    perp = np.array([-u[1], u[0]])
    spread = np.array([abs(np.dot(np.array(e[:2]) - c, perp)) for e in near])
    half = float(np.clip(np.percentile(spread, 80) * 1.6 + 0.04, 0.07, 0.35))
    mid = c + u * 0.05                               # chiziq eshikdan biroz ichkarida — o'tish aniq sezilsin
    a, b = mid - perp * half, mid + perp * half
    line = [[float(np.clip(a[0] / aspect, 0, 1)), float(np.clip(a[1], 0, 1))],
            [float(np.clip(b[0] / aspect, 0, 1)), float(np.clip(b[1], 0, 1))]]
    probe = ((mid[0] + u[0] * 0.1) / aspect, mid[1] + u[1] * 0.1)
    # Taxmin: kamera hovli/uy ICHIDAN eshikka qaragan — eshikdan sahnaga yurgan odam "kirdi".
    inside = 1 if signed_dist(line, probe, aspect) > 0 else -1
    n_in = n_out = 0
    for t in good:
        s = crossing(line, t.xy, aspect)
        if s is not None:
            n_in += s == inside
            n_out += s != inside
    return {"line": line, "inside": inside, "aspect": round(aspect, 4), "confidence": round(conf, 2),
            "tracks": len(good), "crossings": [n_in, n_out], "source": "sd", "confirmed": False, "region": region,
            "center": [float(c[0] / aspect), float(c[1])]}


# ---------------------------------------------------------------------------- rasmlar
def draw_door(frame, door: dict, tracks: List[Track] = ()) -> bytes:
    img = frame.copy()
    h, w = img.shape[:2]
    for t in tracks:
        pts = np.array([[int(x * w), int(y * h)] for x, y in t.xy], np.int32)
        if len(pts) > 1:
            cv2.polylines(img, [pts], False, (200, 200, 200), 1, cv2.LINE_AA)
            cv2.circle(img, tuple(pts[0]), 3, (120, 220, 120), -1)
    (x1, y1), (x2, y2) = door["line"]
    p1, p2 = (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h))
    cv2.line(img, p1, p2, (0, 0, 0), 9, cv2.LINE_AA)
    cv2.line(img, p1, p2, (36, 196, 44), 5, cv2.LINE_AA)
    mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    ln = math.hypot(dx, dy) or 1
    nx, ny = -dy / ln, dx / ln                     # signed_dist > 0 tomoni
    s = int(door.get("inside", 1))
    limits = [0.12 * max(w, h)]
    for pos, size, delta in [(mx, w, nx * s), (my, h, ny * s)]:
        if abs(delta) > 1e-6:
            limits.append(((size - 8 if delta > 0 else 8) - pos) / delta)
    L = max(10, min(limits))
    tip = (int(mx + nx * s * L), int(my + ny * s * L))
    cv2.arrowedLine(img, (int(mx), int(my)), tip, (0, 0, 0), 9, cv2.LINE_AA, tipLength=0.3)
    cv2.arrowedLine(img, (int(mx), int(my)), tip, (36, 196, 44), 5, cv2.LINE_AA, tipLength=0.3)
    label = "ICHKARI (uy)"
    fs = max(0.6, w / 1400)
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, fs, 2)
    org = (int(np.clip(tip[0] - tw / 2, 5, w - tw - 5)), int(np.clip(tip[1] + (th + 12) * (1 if ny * s > 0 else -1), th + 5, h - 5)))
    cv2.rectangle(img, (org[0] - 6, org[1] - th - 6), (org[0] + tw + 6, org[1] + 6), (20, 20, 20), -1)
    cv2.putText(img, label, org, cv2.FONT_HERSHEY_SIMPLEX, fs, (255, 255, 255), 2, cv2.LINE_AA)
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def passage_strip(frames, door) -> Optional[bytes]:
    """Yozuvdan olingan kadrlar. Faqat o'tish kadrida izning oyoq nuqtasini belgilaymiz."""
    tiles = []
    for data, stamp, point in frames:
        frame = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            if point is not None:
                return None
            continue
        lens, (x, y, w, h) = lens_crop(frame, door)
        height = round(480 * lens.shape[0] / lens.shape[1])
        tile = cv2.resize(lens, (480, height), interpolation=cv2.INTER_AREA)

        def pixel(p):
            return round((p[0] - x) / w * 479), round((p[1] - y) / h * (height - 1))

        a, b = map(pixel, door["line"])
        cv2.line(tile, a, b, (36, 196, 44), 3, cv2.LINE_AA)
        if point is not None:
            cv2.circle(tile, pixel(point), 9, (15, 15, 15), 5, cv2.LINE_AA)
            cv2.circle(tile, pixel(point), 9, (0, 165, 255), 3, cv2.LINE_AA)
        cv2.rectangle(tile, (0, 0), (128, 34), (20, 20, 20), -1)
        cv2.putText(tile, stamp, (8, 25), cv2.FONT_HERSHEY_SIMPLEX, .75, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(tile)
    if not tiles:
        return None
    return cv2.imencode(".jpg", np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes()


def _track_frames(track, indices):
    """track_video kabi birinchi kadrdan PTS bo'yicha sanaymiz. FPS o'zgarishi mumkin."""
    with av.open(track.clip) as cap:
        stream = cap.streams.video[0]
        first = next(cap.decode(video=0), None)
        if first is None:
            return
        start = first.time or 0.0
        targets = [(start + track.pts[i][0], i) for i in indices]
        cap.seek(int(targets[0][0] / stream.time_base), stream=stream)
        for raw in cap.decode(video=0):
            if raw.time is None:
                continue
            while targets and raw.time > targets[0][0] + 1e-5:
                targets.pop(0)
            if not targets:
                break
            if abs(raw.time - targets[0][0]) <= 1e-5:
                _, i = targets.pop(0)
                yield i, raw.to_ndarray(format="bgr24")
                if not targets:
                    break


def example_strip(track: Track, door: dict, index: Optional[int] = None) -> Optional[bytes]:
    """Iz bo'yicha 3 ta kadr (oldin / o'tish / keyin) — odam ramkada, eshik chizig'i bilan."""
    if not track.clip or len(track.pts) < 3:
        return None
    if index is None:
        idx = [0, len(track.pts) // 2, len(track.pts) - 1]
    else:
        lo, hi = max(0, index - 5), min(len(track.pts) - 1, index + 5)
        idx = [lo, min(hi - 1, max(lo + 1, index)), hi]
    tiles = []
    for k, (i, fr) in enumerate(_track_frames(track, idx)):
        h, w = fr.shape[:2]
        x1, y1, x2, y2 = track.boxes[i]
        cv2.rectangle(fr, (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h)), (0, 165, 255), 4)
        (a, b), (c, d) = door["line"]
        cv2.line(fr, (int(a * w), int(b * h)), (int(c * w), int(d * h)), (36, 196, 44), 4, cv2.LINE_AA)
        fr, _ = lens_crop(fr, door)
        fr = cv2.resize(fr, (480, round(480 * fr.shape[0] / fr.shape[1])), interpolation=cv2.INTER_AREA)
        cv2.putText(fr, f"{k + 1}", (12, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3, cv2.LINE_AA)
        tiles.append(fr)
    if not tiles:
        return None
    return cv2.imencode(".jpg", np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def examples(tracks: List[Track], door: dict) -> List[Tuple[str, Track, int]]:
    """Eshikdan o'tgan izlar: [("in"|"out", track, index)], eng uzunlari birinchi."""
    out = []
    for t in sorted(tracks, key=lambda t: -len(t.pts)):
        for kind, i, _ in t.passages(door):
            out.append((kind, t, i))
    return out

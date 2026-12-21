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

import cv2
import numpy as np

from .doorgeo import crossing, signed_dist

log = logging.getLogger("doorlearn")
MODEL = os.path.join(os.path.dirname(__file__), "models", "nanodet_2022nov.onnx")
# COCO sinflari -> Frigate yorliqlari (yuk mashinasi Frigate modelida ham "car")
CLASSES = {0: "person", 1: "bicycle", 2: "car", 3: "motorcycle", 5: "bus", 7: "car"}


# ---------------------------------------------------------------------------- odam aniqlash
class PersonDetector:
    """NanoDet-Plus (COCO, 416x416): odam va transport vositalari (CLASSES)."""

    SIZE = 416
    REG_MAX = 7

    def __init__(self, path: str = MODEL, threshold: float = 0.45):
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
    miss: float = 0.0
    label: str = "person"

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


def track_video(path: str, det: PersonDetector, fps: float = 5.0, max_sec: float = 120.0,
                aspect_out: Optional[list] = None, first_frame: Optional[list] = None) -> List[Track]:
    cap = cv2.VideoCapture(path)
    src_fps = cap.get(cv2.CAP_PROP_FPS) or 15.0
    step = max(1, int(round(src_fps / fps)))
    active: List[Track] = []
    done: List[Track] = []
    n = 0
    while True:
        ok = cap.grab()
        if not ok or n / src_fps > max_sec:
            break
        if n % step:
            n += 1
            continue
        ok, frame = cap.retrieve()
        if not ok:
            break
        t = n / src_fps
        n += 1
        h, w = frame.shape[:2]
        if aspect_out is not None and not aspect_out:
            aspect_out.append(w / h)
        if first_frame is not None and not first_frame:
            first_frame.append(frame.copy())
        dets = det.detect(frame)
        used = set()
        for tr in sorted(active, key=lambda tr: -len(tr.pts)):
            best, bi = 0.15, None
            for i, d in enumerate(dets):
                if i in used or d[5] != tr.label:
                    continue
                v = _iou(tr.boxes[-1], d[:4])
                if v > best:
                    best, bi = v, i
            if bi is None:
                tr.miss += 1 / fps
                continue
            used.add(bi)
            d = dets[bi]
            tr.boxes.append(d[:4])
            tr.pts.append((t, (d[0] + d[2]) / 2, d[3]))
            tr.miss = 0
        for i, d in enumerate(dets):
            if i not in used:
                active.append(Track(pts=[(t, (d[0] + d[2]) / 2, d[3])], boxes=[d[:4]], clip=path, label=d[5]))
        still = []
        for tr in active:
            (done if tr.miss > 1.2 else still).append(tr)
        active = still
    cap.release()
    return done + active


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
    L = max(40, int(0.12 * max(w, h)))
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


def example_strip(track: Track, door: dict, n: int = 3) -> Optional[bytes]:
    """Iz bo'yicha 3 ta kadr (oldin / o'tish / keyin) — odam ramkada, eshik chizig'i bilan."""
    if not track.clip or len(track.pts) < 3:
        return None
    cap = cv2.VideoCapture(track.clip)
    idx = [0, len(track.pts) // 2, len(track.pts) - 1]
    tiles = []
    for k, i in enumerate(idx):
        t, _, _ = track.pts[i]
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, fr = cap.read()
        if not ok:
            continue
        h, w = fr.shape[:2]
        x1, y1, x2, y2 = track.boxes[i]
        cv2.rectangle(fr, (int(x1 * w), int(y1 * h)), (int(x2 * w), int(y2 * h)), (0, 165, 255), 4)
        (a, b), (c, d) = door["line"]
        cv2.line(fr, (int(a * w), int(b * h)), (int(c * w), int(d * h)), (36, 196, 44), 4, cv2.LINE_AA)
        fr = cv2.resize(fr, (480, int(480 * h / w)))
        cv2.putText(fr, f"{k + 1}", (12, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3, cv2.LINE_AA)
        tiles.append(fr)
    cap.release()
    if not tiles:
        return None
    return cv2.imencode(".jpg", np.hstack(tiles), [cv2.IMWRITE_JPEG_QUALITY, 85])[1].tobytes()


def examples(tracks: List[Track], door: dict) -> List[Tuple[str, Track]]:
    """Eshikdan o'tgan izlar: [("in"|"out", track)], eng uzunlari birinchi."""
    out = []
    for t in sorted(tracks, key=lambda t: -len(t.pts)):
        s = crossing(door["line"], t.xy, door.get("aspect", 1.0))
        if s is not None:
            out.append(("in" if s == door["inside"] else "out", t))
    return out

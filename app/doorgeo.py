"""Eshik chizig'i geometriyasi: odam izi chiziqni qaysi tomonga kesib o'tganini aniqlash.

Koordinatalar normallashtirilgan (0..1). Frigate izni odamning oyog'i ostidan (ramka pastki
markazi) oladi; SD tahlilida ham xuddi shu nuqta ishlatiladi. x o'qi `aspect` (eni/bo'yi)
ga ko'paytiriladi, shunda masofalar haqiqiy kadr nisbatida hisoblanadi.
"""

import math
from typing import Iterable, List, Optional, Sequence, Tuple

Point = Tuple[float, float]


def _scale(p: Sequence[float], aspect: float) -> Point:
    return (float(p[0]) * aspect, float(p[1]))


def signed_dist(line, p, aspect: float = 1.0) -> float:
    """Nuqtaning chiziqqa ishorali masofasi (chiziq uzunligiga normallangan emas, kadr birligida)."""
    (x1, y1), (x2, y2) = _scale(line[0], aspect), _scale(line[1], aspect)
    px, py = _scale(p, aspect)
    ln = math.hypot(x2 - x1, y2 - y1) or 1e-9
    return ((x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)) / ln


def _seg_param(line, a, b, aspect: float) -> Optional[float]:
    """a->b kesmasi chiziqni kesgan nuqtaning chiziq bo'ylab o'rni (0..1 = eshik ichida)."""
    (x1, y1), (x2, y2) = _scale(line[0], aspect), _scale(line[1], aspect)
    (ax, ay), (bx, by) = _scale(a, aspect), _scale(b, aspect)
    dx, dy, ex, ey = x2 - x1, y2 - y1, bx - ax, by - ay
    den = dx * ey - dy * ex
    if abs(den) < 1e-12:
        return None
    return ((ax - x1) * ey - (ay - y1) * ex) / den


def crossing(line, pts: Iterable[Sequence[float]], aspect: float = 1.0,
             band: float = 0.015, ext: float = 0.15) -> Optional[int]:
    """Iz chiziqni kesib o'tgan bo'lsa, oxirgi barqaror tomon ishorasini (+1/-1), aks holda None.

    band — chiziq atrofidagi "o'lik zona" (ostonada turib qolsa ikki marta sanalmasin);
    ext — chiziq uchlaridan tashqarida ham qancha joy hisobga olinadi (eshik chetidan o'tish).
    """
    stable: List[Tuple[int, Sequence[float]]] = []
    for p in pts:
        d = signed_dist(line, p, aspect)
        if abs(d) < band:
            continue
        s = 1 if d > 0 else -1
        if not stable or stable[-1][0] != s:
            stable.append((s, p))
        else:
            stable[-1] = (s, p)
    if len(stable) < 2:
        return None
    first, last = stable[0][0], stable[-1][0]
    if first == last:
        return None                       # kirib, yana qaytib chiqdi (yoki aksincha)
    for (s0, a), (s1, b) in zip(stable, stable[1:]):
        t = _seg_param(line, a, b, aspect)
        if t is not None and -ext <= t <= 1 + ext:
            return last
    return None


def direction(door: dict, pts, aspect: float = 1.0) -> Optional[str]:
    """'in' (kirdi) / 'out' (chiqdi) / None. door = {"line": [[x,y],[x,y]], "inside": 1|-1}."""
    if not door or not door.get("line"):
        return None
    s = crossing(door["line"], pts, aspect)
    if s is None:
        return None
    return "in" if s == int(door.get("inside", 1)) else "out"


def crossing_index(line, pts, aspect: float = 1.0, band: float = 0.015) -> int:
    """Iz chiziqning narigi tomoniga birinchi o'tgan nuqta indeksi (o'tish vaqtini ko'rsatish uchun)."""
    first = None
    for i, p in enumerate(pts):
        d = signed_dist(line, p, aspect)
        if abs(d) < band:
            continue
        s = 1 if d > 0 else -1
        if first is None:
            first = s
        elif s != first:
            return i
    return max(0, len(list(pts)) - 1)


def region_points(pts, region, margin: float = 0.01):
    """Faqat eshik turgan linza (region = [x, y, eni, bo'yi]) ichidagi nuqtalar — boshqa linza e'tiborsiz."""
    if not region:
        return list(pts)
    x, y, w, h = region
    return [p for p in pts if x - margin <= p[0] <= x + w + margin and y - margin <= p[1] <= y + h + margin]


def door_region(line, aspect: float = 1.0):
    """Eshik chizig'i turgan linza: ikki linzali (ustma-ust) kadrda pastki/yuqori yarmi, aks holda butun kadr."""
    mx, my = (line[0][0] + line[1][0]) / 2, (line[0][1] + line[1][1]) / 2
    r = 1.0 / aspect if aspect else 1.0
    if 0.95 <= r <= 1.3:
        return [0.0, 0.0, 1.0, 0.5] if my < 0.5 else [0.0, 0.5, 1.0, 0.5]
    if 3.2 <= aspect <= 4.2:
        return [0.0, 0.0, 0.5, 1.0] if mx < 0.5 else [0.5, 0.0, 0.5, 1.0]
    return [0.0, 0.0, 1.0, 1.0]


def second_lens(aspect: float):
    """Ikki linzali kamerada "2-kamera" (mini app'dagi kabi: pastki yoki o'ng yarmi); bitta linza — None."""
    r = 1.0 / aspect if aspect else 1.0
    if 0.95 <= r <= 1.3:
        return [0.0, 0.5, 1.0, 0.5]
    if 3.2 <= aspect <= 4.2:
        return [0.5, 0.0, 0.5, 1.0]
    return None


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



def edge_side(door):
    """Chiziq linza chetiga yaqin bo'lsa, kadrdan chiqish tomoni (+1/-1).

    Bu belgi uy tomoni bilan bir xil bo'lishi shart emas. Masalan, hovlini
    ichkaridan ko'rsatuvchi kamerada kadrdan chiqish uydan chiqish bo'ladi.
    """
    (ax, ay), (bx, by) = door["line"]
    x, y, w, h = door.get("region") or (0, 0, 1, 1)
    mx, my = ((ax + bx) / 2 - x) / w, ((ay + by) / 2 - y) / h
    aspect = door.get("aspect", 1.0)
    dx, dy = (bx - ax) * aspect, by - ay
    side = 0
    if abs(dy) >= abs(dx) and min(mx, 1 - mx) <= 0.16:
        side = -dy if mx > 0.5 else dy
    elif abs(dx) > abs(dy) and min(my, 1 - my) <= 0.16:
        side = dx if my > 0.5 else -dx
    return (1 if side > 0 else -1) if side else None


def passages(door, pts, *, label="person", ended=True, times=None, boxes=None):
    """Barcha o'tishlar: (in/out, asl nuqta indeksi, chetdagi izdan taxmin).

    Masofa linza balandligida. Frigate izlari siyrak, shu sababli ketma-ket
    ikkita uzoq nuqta ham kesmani kesib o'tishni tasdiqlashi mumkin.
    """
    if not door or not door.get("line") or len(pts) < 2:
        return []
    line = door["line"]
    asp = door.get("aspect", 1.0)
    x, y, w, h = door.get("region") or (0, 0, 1, 1)
    inside = int(door.get("inside", 1))
    (ax, ay), (bx, by) = line
    dx, dy = (bx - ax) * asp, by - ay
    length2 = dx * dx + dy * dy
    if length2 < 1e-10:
        return []

    def kind(sign):
        return "in" if sign == inside else "out"

    def valid(p):
        # Linzalar chegarasidagi y=0.5 yuqori linzadagi ramkaning pasti bo'lishi mumkin.
        return x <= p[0] <= x + w and y <= p[1] <= y + h and (not y or p[1] > y)

    dist = [signed_dist(line, p, asp) / h if valid(p) else None for p in pts]
    hits = []
    prev = None
    for i, d in enumerate(dist):
        if d is None:
            prev = None
            continue
        if abs(d) < 0.024:
            continue
        if prev is not None and d * dist[prev] < 0:
            u = _seg_param(line, pts[prev], pts[i], asp)
            if u is not None and -0.15 <= u <= 1.15:
                hits.append((kind(1 if d > 0 else -1), i, False))
        prev = i
    if hits or label != "person" or len(pts) < 3:
        return hits

    # Chetda oyoq ostonaga yetmasdan devor ortida yo'qoladi. Faqat
    # eshik kengligida, unga tik yo'nalgan, ancha siljigan izlarni olamiz.
    edge = edge_side(door)
    if not edge:
        return []
    for at_end in (False, True):
        if at_end and not ended:
            continue
        i = len(pts) - 1 if at_end else 0
        if dist[i] is None or not -0.13 <= edge * dist[i] <= 0.06:
            continue
        px, py = pts[i]
        u = ((px - ax) * asp * dx + (py - ay) * dy) / length2
        # Kichik ramka (masalan, faqat bosh) uchun eshik uchlarini
        # uzaytirmaymiz: bir odam ikki marta sanalmasin.
        small = boxes and (boxes[i][3] - boxes[i][1]) < 0.16 * h
        ext = 0 if small else 0.15
        if not -ext <= u <= 1 + ext:
            continue
        step = -1 if at_end else 1
        for j in range(i + step, len(pts) if step > 0 else -1, step):
            if dist[j] is None or (times is not None and abs(times[i] - times[j]) > 10):
                break
            progress = edge * (dist[i] - dist[j])
            if progress < -0.04:
                break
            if abs(i - j) < 2:
                continue
            vx, vy = (px - pts[j][0]) * asp / h, (py - pts[j][1]) / h
            travel = math.hypot(vx, vy)
            # Yozuv harakatdan boshlansa, odam allaqachon ostonada:
            # oyoq devor ortida, ramka esa kadr chetiga siljib torayadi.
            partial = False
            if (at_end and boxes and not small and abs(dist[i]) < 0.055 and abs(dist[j]) < 0.08
                    and progress >= 0.01 and (times is None or 0.45 <= abs(times[i] - times[j]) <= 3)):
                a, b, c, d = boxes[i]
                vertical = abs(dy) >= abs(dx)
                outward = vx * (-edge if dy > 0 else edge) if vertical else vy * (edge if dx > 0 else -edge)
                clipped = min(a - x, x + w - c) / w if vertical else min(b - y, y + h - d) / h
                partial = outward >= 0.03 and clipped <= 0.05
                if abs(i - j) == 2:
                    # Kam FPS: uchta nuqtaning hammasi bir tomonga yurishi kerak.
                    axis = 0 if vertical else 1
                    mid = pts[i + step][axis]
                    partial = partial and (pts[i][axis] - mid) * (mid - pts[j][axis]) > 0
            if partial or (progress >= 0.14 and progress >= 0.60 * travel):
                hits.append((kind(edge if at_end else -edge), i, True))
                break
    return hits

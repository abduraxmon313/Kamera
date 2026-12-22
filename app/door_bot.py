"""Bot: eshikni o'rganish (/eshik) va vaqt oralig'idagi videoni tekshirish (/tekshir).

/eshik            — SD-karta "Harakat" yozuvlaridan odamlar qayerdan kirib-chiqishini o'rganadi.
/tekshir 14:08 14:10 — shu oraliq videosini (Frigate yozuvi, bo'lmasa SD) AI bilan tahlil qiladi:
                    eshik bo'lsa kim/nima kirdi-chiqdi deb hisobot beradi, bo'lmasa shu videodan
                    eshikni o'rganib, foydalanuvchiga tasdiqlatadi.
"""

import asyncio
import calendar
import logging
import os
import re
import shutil
import tempfile
import time
from datetime import date, datetime, time as clock_time, timedelta

from aiogram import F
from aiogram.filters import Command
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           Message, WebAppInfo)

from .doorgeo import door_region, second_lens, edge_side
from .doorlearn import (PersonDetector, draw_door, example_strip, examples, learn_door, only_region,
                        track_video)
from .presence import EVENT_LOOKBACK, LABELS, TZ, event_passages

log = logging.getLogger("door.bot")
MAX_CLIPS = int(os.environ.get("DOOR_LEARN_CLIPS", 10))
CLIP_SEC = 60
CHECK_MAX_MIN = 15                       # /tekshir: eng uzun oraliq


def _word(label: str) -> str:
    return "odam" if label == "person" else LABELS.get(label, label).lower()


RANGE_HELP = ("Foydalanish: <b>/{cmd} 14:43 14:45</b> (bugun)\n"
              "yoki <b>/{cmd} 14:43 14:45 21.12</b> — oraliq {mins} daqiqagacha.\n"
              "Sana o'rniga <b>kecha</b> deb yozish ham mumkin.")


def range_minutes(a, b) -> float:
    return ((b[0] * 3600 + b[1] * 60 + b[2]) - (a[0] * 3600 + a[1] * 60 + a[2])) / 60


def range_epoch(d, hms):
    return datetime(d.year, d.month, d.day, *hms, tzinfo=TZ).timestamp()


def recording_time(start, offset, segments):
    """MP4 ichidagi sekund -> Frigate vaqti. Yo'q bo'laklar sanalmaydi."""
    remaining = offset
    for segment in segments:
        a = max(start, float(segment["start_time"]))
        length = max(0, float(segment["end_time"]) - a)
        if remaining < length:
            return a + remaining
        remaining -= length
    return start + offset if not segments else float(segments[-1]["end_time"]) + remaining


def parse_range(args: str, today: date):
    """Vaqt vaqt [sana]. Avvalgi 'sana vaqt vaqt' shakli ham ishlaydi."""
    parts = (args or "").split()
    d = today
    if len(parts) == 3:
        # Uchta nuqtali qiymat noaniq bo'lsa, eski sana-birinchi shaklini saqlaymiz.
        last = ":" in parts[0] or parts[-1].lower() == "kecha" or "-" in parts[-1] or parts[-1].count(".") == 2
        ds = parts.pop(-1 if last else 0)
        m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?", ds)
        if ds.lower() == "kecha":
            d = today - timedelta(days=1)
        elif m:
            y = int(m.group(3)) if m.group(3) else today.year
            d = date(y + 2000 if y < 100 else y, int(m.group(2)), int(m.group(1)))
        else:
            d = date.fromisoformat(ds)
    if len(parts) != 2:
        raise ValueError
    hm = []
    for p in parts:
        m = re.match(r"^(\d{1,2})[:.](\d{2})(?::(\d{2}))?$", p)
        if not m:
            raise ValueError
        h, minute, sec = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        if h >= 24 or minute >= 60 or sec >= 60:
            raise ValueError
        hm.append((h, minute, sec))
    return d, hm[0], hm[1]


class DoorBot:
    def __init__(self, bot, store, hub, settings, frigate=None):
        from .sd import SDService
        self.bot, self.store, self.hub, self.s = bot, store, hub, settings
        self.frigate = frigate
        self.sd = SDService(hub)
        self.sess = {}            # chat_id -> o'rganish natijasi (izlar, misollar, vaqtinchalik papka)
        self.last_check = {}      # chat_id -> oxirgi /tekshir natijasi (eshikni shundan o'rganish uchun)
        self.busy = False
        self._det = None

    def _editor_btn(self):
        if not self.s.public_url:
            return []
        return [InlineKeyboardButton(text="✏️ O'zim chizaman", web_app=WebAppInfo(url=self.s.public_url + "/?door=1"))]

    def _cleanup(self, chat_id):
        old = self.sess.pop(chat_id, None)
        if old and old.get("dir"):
            chk = self.last_check.get(chat_id)
            if not chk or chk.get("dir") != old["dir"]:
                shutil.rmtree(old["dir"], ignore_errors=True)

    async def _detector(self):
        if self._det is None:
            self._det = await asyncio.to_thread(PersonDetector)
        return self._det

    async def _analyze(self, path, tracks, frames, aspect, door=None):
        det = await self._detector()
        asp, ff = [], []
        tr = await asyncio.to_thread(track_video, path, det, 5.0, CHECK_MAX_MIN * 60 + 30, asp, ff, door)
        if asp:
            aspect[0] = asp[0]
        if ff:
            frames.append((sum(len(t.pts) >= 4 for t in tr), ff[0]))
        tracks += tr
        return tr

    # ------------------------------------------------------------------ /eshik: SD yozuvlardan
    def _pick_recordings(self):
        recs = []
        for k in range(3):                                   # bugun, kecha, o'tgan kun
            try:
                recs += self.sd.list_day(date.today() - timedelta(days=k))
            except Exception as e:
                log.info("SD ro'yxati olinmadi: %s", e)
        recs.sort(key=lambda r: (r.type != 2, -r.start))    # avval "Harakat", eng yangilari
        return recs[:MAX_CLIPS]

    async def learn(self, chat_id):
        self.busy = True
        tmp = tempfile.mkdtemp(prefix="eshik_")
        msg = await self.bot.send_message(chat_id, "⏳ SD-karta yozuvlarini qidiryapman…")
        try:
            recs = await asyncio.to_thread(self._pick_recordings)
            if not recs:
                await msg.edit_text("SD-kartada so'nggi 3 kunda yozuv topilmadi (yoki kamera javob bermadi). "
                                    "Kimdir eshikdan o'tgan vaqtni bilsangiz: /tekshir 14:08 14:10")
                return
            tracks, frames, aspect = [], [], [1.0]
            for i, r in enumerate(recs, 1):
                await msg.edit_text(f"⏳ {len(recs)} ta yozuvdan {i}-sini yuklab, tahlil qilyapman…\n"
                                    f"Hozircha {sum(len(t.pts) >= 4 for t in tracks)} ta iz topildi.\n"
                                    "(4G orqali — bir necha daqiqa olishi mumkin)")
                try:
                    path = await asyncio.to_thread(self.sd.clip, r, r.start, min(CLIP_SEC, max(5, r.end - r.start)))
                except Exception as e:
                    log.info("SD klip olinmadi: %s", e)
                    continue
                if not path:
                    continue
                dst = os.path.join(tmp, f"{r.id}.mp4")
                shutil.move(path, dst)
                await self._analyze(dst, tracks, frames, aspect)
            if await self._present(chat_id, msg, tracks, frames, aspect[0], tmp,
                                   f"🚪 {len(recs)} ta yozuvni tahlil qildim"):
                tmp = None
        except Exception as e:
            log.exception("eshikni o'rganish xatosi")
            await msg.edit_text(f"❌ Xato: {e}")
        finally:
            self.busy = False
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    async def _present(self, chat_id, msg, tracks, frames, aspect, tmp, title) -> bool:
        """Izlardan eshikni topib, rasm bilan "to'g'rimi?" deb so'raydi. True — sessiya ochildi."""
        region = second_lens(aspect)                      # eshik faqat 2-kamerada; 1-kamera e'tiborsiz
        tracks = only_region(tracks, region)
        door = learn_door(tracks, aspect)
        if door:
            door["region"] = region or door_region(door["line"], aspect)
        if not door or not frames:
            btn = self._editor_btn()
            await msg.edit_text("Videoda eshikdan kirib-chiqayotgan odam yoki mashina topilmadi. "
                                "Boshqa vaqtni /tekshir bilan ko'rsating yoki eshikni o'zingiz chizing.",
                                reply_markup=InlineKeyboardMarkup(inline_keyboard=[btn]) if btn else None)
            return False
        self._cleanup(chat_id)
        frame = max(frames, key=lambda x: x[0])[1]
        self.sess[chat_id] = {"door": door, "tracks": tracks, "dir": tmp, "asked": set(), "t": time.time(),
                              "frame": frame}
        jpg = draw_door(frame, door, [t for t in tracks if len(t.pts) >= 4])
        conf = int(door["confidence"] * 100)
        text = (f"{title}, {door['tracks']} ta harakat izi topildi.\n\n"
                "Eshik shu yerda deb hisobladim (<b>yashil chiziq</b>), strelka — <b>uy ichkarisi</b>.\n"
                f"Ishonch: {conf}%")
        if door["confidence"] < 0.5:
            text += "\n⚠️ Ishonch past: aniq bir eshik ko'rinmadi. O'zingiz chizganingiz ma'qul."
        kb = [[InlineKeyboardButton(text="✅ Eshik to'g'ri", callback_data="door:ok"),
               InlineKeyboardButton(text="❌ Noto'g'ri", callback_data="door:no")]]
        if self._editor_btn():
            kb.append(self._editor_btn())
        await msg.delete()
        await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "eshik.jpg"), caption=text, parse_mode="HTML",
                                  reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
        return True

    # ------------------------------------------------------------------ /tekshir: vaqt oralig'i
    async def _fetch_range(self, d, a, b, tmp):
        """[(yo'l, boshlanish_vaqti_epoch, mahalliy_vaqtmi)] — Frigate yozuvi, bo'lmasa SD."""
        local = lambda hms: datetime(d.year, d.month, d.day, *hms)
        out = []
        if self.frigate:
            s, e = range_epoch(d, a), range_epoch(d, b)
            try:
                data = await self.frigate.recording_clip("kamera", s - 3, e + 3)
            except Exception as ex:
                log.info("Frigate yozuvi olinmadi: %s", ex)
                data = None
            if data and len(data) > 20000:
                p = os.path.join(tmp, "frigate.mp4")
                with open(p, "wb") as f:
                    f.write(data)
                return [(p, s - 3, False)], "Frigate yozuvi"
        # SD-karta: kamera mahalliy vaqtni "UTC go'yo" saqlaydi
        s = calendar.timegm(local(a).timetuple())
        e = calendar.timegm(local(b).timetuple())
        recs = await asyncio.to_thread(self.sd.list_day, d)
        for r in sorted(recs, key=lambda r: r.start):
            if r.end <= s or r.start >= e:
                continue
            at = max(r.start, s)
            path = await asyncio.to_thread(self.sd.clip, r, at, max(5, min(r.end, e) - at))
            if path:
                dst = os.path.join(tmp, f"sd_{r.id}_{at}.mp4")
                shutil.move(path, dst)
                out.append((dst, at, True))
        return out, "SD-karta yozuvi"

    async def _recorded_passages(self, chat_id, door, start, end):
        """Jonli xabardagi izlarni o'sha usulda ko'rsatadi. Holatni o'zgartirmaydi."""
        if not self.frigate or not door.get("line"):
            return []
        try:
            # Frigate 'after' filtri o'tish vaqtini emas, voqea boshini tekshiradi.
            events = await self.frigate.events(start - EVENT_LOOKBACK, 500, before=end)
        except Exception as ex:
            log.info("Frigate izlari olinmadi: %s", ex)
            return ["Frigate izlarini olib bo'lmadi."]
        hits = [(ts, kind, ev, inferred) for ev in events
                for kind, ts, inferred in event_passages(ev, door) if start <= ts < end]
        if not hits:
            return []
        lines = ["Frigate izlari (jonli xabardagi usul):"]
        for i, (ts, kind, ev, inferred) in enumerate(sorted(hits, key=lambda hit: hit[0])[:10]):
            stamp = datetime.fromtimestamp(ts, TZ).strftime("%H:%M:%S")
            verb = "KIRDI" if kind == "in" else "CHIQDI"
            line = f"{stamp} — {_word(ev['label'])} {verb}" + (" (taxmin)" if inferred else "")
            if i < 4:
                try:
                    jpg = await self.frigate.crossing_photo(ev, door, ts)
                    if jpg:
                        await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "ostona.jpg"),
                                                  caption=f"Frigate · {line}\nYashil chiziq — ostona, doira — o'tish izi.")
                    else:
                        line += " · kadr topilmadi"
                except Exception as ex:
                    log.info("o'tish rasmi yuborilmadi: %s", ex)
                    line += " · rasm yuborilmadi"
            lines.append(line)
        return lines

    async def check(self, chat_id, d, a, b):
        self.busy = True
        previous = self.last_check.pop(chat_id, None)
        if previous and previous.get("dir") != self.sess.get(chat_id, {}).get("dir"):
            shutil.rmtree(previous["dir"], ignore_errors=True)
        tmp = tempfile.mkdtemp(prefix="tekshir_")
        fmt = "%H:%M:%S" if a[2] or b[2] else "%H:%M"
        span = f"{d:%d.%m.%Y} {clock_time(*a):{fmt}}–{clock_time(*b):{fmt}}"
        msg = await self.bot.send_message(chat_id, f"⏳ {span} oralig'idagi videoni olyapman…")
        keep = False
        try:
            door = self.store.get("door") or {}
            start, end = range_epoch(d, a), range_epoch(d, b)
            recorded = await self._recorded_passages(chat_id, door, start, end)
            files, source = await self._fetch_range(d, a, b, tmp)
            if not files:
                await msg.edit_text("\n".join([f"{span} oralig'ida video topilmadi.", *recorded]))
                return
            await msg.edit_text(f"⏳ {source} olindi, AI bilan tahlil qilyapman (odamlar va mashinalar)…")
            tracks, frames, aspect, base = [], [], [1.0], {}
            for path, t0, is_local in files:
                base[path] = (t0, is_local)
                await self._analyze(path, tracks, frames, aspect, door)
            region = door.get("region") or second_lens(aspect[0])
            moving = [t for t in only_region(tracks, region)
                      if len(t.pts) >= 3 and t.length(aspect[0]) > 0.05 * (region[3] if region else 1)]

            segments = []
            if self.frigate and source == "Frigate yozuvi":
                try:
                    segments = await self.frigate.segments("kamera", start - 3, end + 3)
                except Exception as ex:
                    log.info("Frigate yozuv vaqtlari olinmadi: %s", ex)

            def clock(tr, i=0):
                t0, is_local = base.get(tr.clip, (0, False))
                if not is_local and not segments:
                    mins, secs = divmod(round(tr.pts[i][0]), 60)
                    return f"klip +{mins:02d}:{secs:02d}"
                ts = recording_time(t0, tr.pts[i][0], segments)
                dt = datetime.utcfromtimestamp(ts) if is_local or not TZ else datetime.fromtimestamp(ts, TZ)
                return dt.strftime("%H:%M:%S")

            # Bitta velosiped va uning egasi bir nechta izga bo'linishi mumkin.
            seen = ", ".join(sorted({_word(t.label) for t in moving})) or "harakat izi yo'q"
            if not door or not door.get("line"):
                self.last_check[chat_id] = {"dir": tmp}
                keep = await self._present(chat_id, msg, tracks, frames, aspect[0], tmp,
                                           f"🔍 {span} ({source}): {seen}.\n\nEshik hali sozlanmagan — shu videodan o'rgandim")
                return
            found = [(kind, t, i, inferred) for t in moving for kind, i, inferred in t.passages(door)]
            if segments:
                # Uch soniyalik zaxira kadrlar izni to'ldiradi, hisobot oralig'ini uzaytirmaydi.
                found = [hit for hit in found
                         if start <= recording_time(start - 3, hit[1].pts[hit[2]][0], segments) < end]
            found.sort(key=lambda hit: clock(hit[1], hit[2]))
            lines = [f"🔍 <b>{span}</b> ({source})", *recorded, f"Mahalliy tahlil: {seen}."]
            if door.get("visible") is False:
                lines.append("⚠️ Jonli kuzatuv to'xtagan. Yozuv oxirgi saqlangan chiziq bilan solishtirildi.")
            if not found:
                if len(recorded) > 1:
                    lines.append("\nMahalliy video tahlilida qo'shimcha tasdiq topilmadi.")
                    await msg.edit_text("\n".join(lines), parse_mode="HTML")
                    return
                lines.append("\nVideo tahlilida o'tish tasdiqlanmadi. " + (
                    "Harakat izi eshikdan o'tmadi yoki ostonagacha yetmadi." if moving else
                    "Yetarli uzunlikdagi iz yo'q. Yozuv va detektor natijasini tekshiring."))
                if frames:
                    jpg = await asyncio.to_thread(draw_door, max(frames, key=lambda f: f[0])[1], door, moving)
                    await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "izlar.jpg"),
                                              caption="Yashil — saqlangan eshik, kulrang — topilgan izlar.")
                self.last_check[chat_id] = {"tracks": tracks, "frames": frames, "aspect": aspect[0], "dir": tmp}
                keep = True
                kb = [[InlineKeyboardButton(text="🔍 Shu videodan eshikni o'rganish", callback_data="door:relearn")]]
                if self._editor_btn():
                    kb.append(self._editor_btn())
                await msg.edit_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
                return
            if source == "Frigate yozuvi":
                lines.append("Video tahlili (vaqt taxminiy):" if segments else
                             "Video tahlili (klip boshidan o'tgan vaqt):")
            for kind, t, i, inferred in found[:30]:
                icon = ("🏠" if kind == "in" else "🚶") if t.label == "person" else "🚗"
                verb = "KIRDI" if kind == "in" else "CHIQDI"
                lines.append(f"{icon} {clock(t, i)} — {_word(t.label)} {verb}" + (" (taxmin)" if inferred else ""))
            if len(found) > 30:
                lines.append(f"… yana {len(found) - 30} ta")
            await msg.edit_text("\n".join(lines), parse_mode="HTML")
            for kind, t, i, inferred in found[:4]:
                jpg = await asyncio.to_thread(example_strip, t, door, i)
                if jpg:
                    verb = "kirdi" if kind == "in" else "chiqdi"
                    await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "tekshir.jpg"),
                                              caption=f"Mahalliy tahlil · {clock(t, i)} — {_word(t.label)} {verb}" + (" (taxmin)" if inferred else ""))
        except Exception as e:
            log.exception("tekshirish xatosi")
            await msg.edit_text(f"❌ Xato: {e}")
        finally:
            self.busy = False
            if not keep:
                shutil.rmtree(tmp, ignore_errors=True)

    async def send_range(self, chat_id, d, a, b):
        """/video 14:43 14:45 — shu oraliq yozuvini (Frigate, bo'lmasa SD) chatga MP4 qilib yuboradi."""
        from aiogram.types import FSInputFile
        tmp = tempfile.mkdtemp(prefix="video_")
        span = f"{a[0]:02d}:{a[1]:02d}–{b[0]:02d}:{b[1]:02d}"
        msg = await self.bot.send_message(chat_id, f"🎥 {d.strftime('%d.%m')} {span} yozuvini tayyorlayapman…")
        try:
            files, source = await self._fetch_range(d, a, b, tmp)
            if not files:
                await msg.edit_text(f"{span} oralig'ida yozuv topilmadi (Frigate'da ham, SD-kartada ham).")
                return
            sent = 0
            for i, (path, _, _) in enumerate(files, 1):
                if os.path.getsize(path) > 49 * 1024 * 1024:
                    await self.bot.send_message(chat_id, "❌ Video 50 MB dan katta — qisqaroq oraliq yozing.")
                    continue
                part = f" ({i}/{len(files)}-qism)" if len(files) > 1 else ""
                await self.bot.send_video(
                    chat_id, FSInputFile(path, filename=f"kamera_{d.strftime('%d.%m')}_{span.replace(':', '-').replace('–', '_')}.mp4"),
                    caption=f"🎥 {d.strftime('%d.%m')} {span}{part} — {source}", supports_streaming=True)
                sent += 1
            if sent:
                await msg.delete()
        except Exception as e:
            log.exception("video yuborish xatosi")
            await msg.edit_text(f"❌ Xato: {e}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    async def ask_example(self, chat_id):
        """Eshikdan o'tgan bitta odamni ko'rsatib, yo'nalishni so'raydi."""
        s = self.sess.get(chat_id)
        if not s:
            return False
        door = s["door"]
        for kind, tr, i in examples(s["tracks"], door):
            if kind in s["asked"]:
                continue
            jpg = await asyncio.to_thread(example_strip, tr, door, i)
            if not jpg:
                continue
            s["asked"].add(kind)
            word = "UYGA KIRDI" if kind == "in" else "UYDAN CHIQDI"
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Ha, to'g'ri", callback_data="door:yes"),
                InlineKeyboardButton(text="↔️ Yo'q, teskari", callback_data="door:flip")]])
            await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "misol.jpg"),
                                      caption=f"1 → 2 → 3: bu {_word(tr.label)} <b>{word}</b> deb hisobladim. To'g'rimi?",
                                      parse_mode="HTML", reply_markup=kb)
            return True
        return False

    async def finish(self, chat_id, text):
        self._cleanup(chat_id)
        await self.bot.send_message(chat_id, text)

    # ------------------------------------------------------------------ ishlovchilar
    def register(self, dp, admin_filter):
        @dp.message(Command("eshik"), admin_filter)
        async def door_cmd(m: Message):
            d = self.store.get("door")
            if d and d.get("line"):
                st = "✅ tasdiqlangan" if d.get("confirmed") else "taxminiy (hali tasdiqlanmagan)"
                text = f"🚪 Eshik sozlangan: {st}.\nQayta o'rganish yoki o'zingiz chizish mumkin."
                if d.get("visible") is False:
                    text += "\n⚠️ Eshik ko'rinmayapti, jonli xabarlar to'xtagan."
                elif not self.frigate:
                    text += "\n⚠️ FRIGATE_URL sozlanmagan, jonli xabarlar o'chiq."
                elif edge_side(d):
                    text += "\nKadr chetidagi eshik. Ostonada uzilgan izlar taxmin sifatida ko'rsatiladi."
            else:
                text = ("🚪 Eshik hali sozlanmagan — kim kirib-chiqqanini aniqlash uchun kerak "
                        "(ko'chadagi odamlar haqida xabar bermayman).\n\n"
                        "Eng oson yo'l: kimdir eshikdan o'tgan vaqtni yozing, o'sha videodan o'rganaman:\n"
                        "/tekshir 14:08 14:10\n\nYoki SD-kartadagi so'nggi yozuvlardan o'zim qidiraman:")
            kb = [[InlineKeyboardButton(text="🔍 SD yozuvlardan o'rganish", callback_data="door:learn")]]
            if self._editor_btn():
                kb.append(self._editor_btn())
            if d and d.get("line"):
                kb.append([InlineKeyboardButton(text="🗑 Eshikni o'chirish", callback_data="door:del")])
            await m.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

        @dp.message(Command("tekshir"), admin_filter)
        async def check_cmd(m: Message):
            args = " ".join((m.text or "").split()[1:])
            today = datetime.now(TZ).date() if TZ else date.today()
            try:
                d, a, b = parse_range(args, today)
                mins = range_minutes(a, b)
                if mins <= 0 or mins > CHECK_MAX_MIN:
                    raise ValueError
            except (ValueError, TypeError):
                await m.answer(RANGE_HELP.format(cmd="tekshir", mins=CHECK_MAX_MIN) + "\n\n"
                               "Shu vaqtdagi videoni AI bilan tekshiraman: kim/nima eshikdan kirdi-chiqdi. "
                               "Eshik sozlanmagan bo'lsa — shu videodan o'rganaman.", parse_mode="HTML")
                return
            if self.busy:
                await m.answer("⏳ Oldingi tahlil hali tugamadi, biroz kuting.")
                return
            asyncio.create_task(self.check(m.chat.id, d, a, b))

        @dp.callback_query(F.data == "door:learn", admin_filter)
        async def door_learn(cb: CallbackQuery):
            if self.busy:
                await cb.answer("Tahlil allaqachon ketyapti", show_alert=True)
                return
            await cb.answer("Boshlandi")
            asyncio.create_task(self.learn(cb.message.chat.id))

        @dp.callback_query(F.data == "door:relearn", admin_filter)
        async def door_relearn(cb: CallbackQuery):
            chk = self.last_check.get(cb.message.chat.id)
            if not chk or not chk.get("tracks"):
                await cb.answer("Natija eskirgan, /tekshir ni qayta yuboring", show_alert=True)
                return
            await cb.answer()
            await cb.message.edit_reply_markup(reply_markup=None)
            msg = await cb.message.answer("⏳ Shu videodan eshikni o'rganyapman…")
            await self._present(cb.message.chat.id, msg, chk["tracks"], chk["frames"], chk["aspect"], chk["dir"],
                                "🔍 Tekshirilgan videoda")

        @dp.callback_query(F.data == "door:ok", admin_filter)
        async def door_ok(cb: CallbackQuery):
            s = self.sess.get(cb.message.chat.id)
            if not s:
                await cb.answer("Natija eskirgan, qaytadan /eshik", show_alert=True)
                return
            s["door"]["visible"] = True
            await self.store.set("door", dict(s["door"]))
            dw = getattr(self.hub, "doorwatch", None)
            if dw is not None:                               # eshik topilgan kadr — langar namunasi
                await dw.set_reference(s["door"]["line"], s.get("frame"))
            await cb.answer("Saqlandi")
            await cb.message.edit_reply_markup(reply_markup=None)
            if not await self.ask_example(cb.message.chat.id):
                await self.finish(cb.message.chat.id, "✅ Eshik saqlandi. Videoda eshikdan o'tgan aniq misol "
                                  "topilmadi — birinchi haqiqiy xabarda «↔️ Yo'nalish noto'g'ri» tugmasi bilan "
                                  "tuzatishingiz mumkin.")

        @dp.callback_query(F.data.in_({"door:yes", "door:flip"}), admin_filter)
        async def door_dir(cb: CallbackQuery):
            chat = cb.message.chat.id
            s = self.sess.get(chat)
            if not s:
                await cb.answer("Natija eskirgan, qaytadan /eshik", show_alert=True)
                return
            if cb.data == "door:flip":
                s["door"]["inside"] = -int(s["door"]["inside"])
                s["asked"] = {"in" if k == "out" else "out" for k in s["asked"]}   # javob berilgan misol teskari edi
            s["door"]["confirmed"] = True
            s["door"]["wrong"] = 0
            await self.store.set("door", dict(s["door"]))
            await cb.message.edit_reply_markup(reply_markup=None)
            await cb.answer("Rahmat!")
            if len(s["asked"]) < 2 and await self.ask_example(chat):
                return                                       # ikkinchi yo'nalishni ham tekshirib olamiz
            await self.finish(chat, "✅ Tayyor! Eshik va yo'nalish saqlandi. Endi eshikdan kim (yoki qaysi "
                                    "mashina) kirsa yoki chiqsa, rasm bilan xabar beraman.")

        @dp.callback_query(F.data == "door:no", admin_filter)
        async def door_no(cb: CallbackQuery):
            self._cleanup(cb.message.chat.id)
            await cb.answer()
            await cb.message.edit_reply_markup(reply_markup=None)
            btn = self._editor_btn()
            await cb.message.answer("Tushunarli. Eshikni mini app'da o'zingiz chizing: ikki nuqtani bosing "
                                    "(eshik ostonasining ikki cheti), keyin uy ichkarisi tomonini tanlang.",
                                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[btn]) if btn else None)

        @dp.callback_query(F.data == "door:del", admin_filter)
        async def door_del(cb: CallbackQuery):
            await self.store.set("door", {})
            await self.store.set("door_refs", [])
            await cb.answer("O'chirildi")
            await cb.message.edit_text("🗑 Eshik o'chirildi. Eshik qayta sozlanmaguncha kirdi/chiqdi xabari bo'lmaydi.")

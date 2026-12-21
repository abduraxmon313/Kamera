"""Bot: /eshik — eshikni SD-karta yozuvlaridan o'rganish va foydalanuvchi bilan tasdiqlash."""

import asyncio
import logging
import os
import shutil
import tempfile
import time
from datetime import date, timedelta

from aiogram import F
from aiogram.filters import Command
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           Message, WebAppInfo)

from .doorlearn import PersonDetector, draw_door, example_strip, examples, learn_door, track_video

log = logging.getLogger("door.bot")
MAX_CLIPS = int(os.environ.get("DOOR_LEARN_CLIPS", 10))
CLIP_SEC = 60


class DoorBot:
    def __init__(self, bot, store, hub, settings):
        from .sd import SDService
        self.bot, self.store, self.hub, self.s = bot, store, hub, settings
        self.sd = SDService(hub)
        self.sess = {}            # chat_id -> o'rganish natijasi (izlar, misollar, vaqtinchalik papka)
        self.busy = False
        self._det = None

    def _editor_btn(self):
        if not self.s.public_url:
            return []
        return [InlineKeyboardButton(text="✏️ O'zim chizaman", web_app=WebAppInfo(url=self.s.public_url + "/?door=1"))]

    def _cleanup(self, chat_id):
        old = self.sess.pop(chat_id, None)
        if old and old.get("dir"):
            shutil.rmtree(old["dir"], ignore_errors=True)

    # ------------------------------------------------------------------ o'rganish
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
                await msg.edit_text("SD-kartada so'nggi 3 kunda yozuv topilmadi. Kamerada SD-karta borligini tekshiring.")
                return
            if self._det is None:
                self._det = await asyncio.to_thread(PersonDetector)
            tracks, frames, aspect = [], [], [1.0]
            for i, r in enumerate(recs, 1):
                await msg.edit_text(f"⏳ {len(recs)} ta yozuvdan {i}-sini yuklab, tahlil qilyapman…\n"
                                    f"Hozircha {sum(len(t.pts) >= 4 for t in tracks)} ta odam izi topildi.\n"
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
                asp, ff = [], []
                tr = await asyncio.to_thread(track_video, dst, self._det, 5.0, CLIP_SEC, asp, ff)
                if asp:
                    aspect[0] = asp[0]
                if ff:
                    frames.append((sum(len(t.pts) >= 4 for t in tr), ff[0]))
                tracks += tr
            door = learn_door(tracks, aspect[0])
            if not door or not frames:
                await msg.edit_text("Yozuvlarda yetarlicha odam harakati topilmadi. Keyinroq yana urinib ko'ring "
                                    "yoki eshikni mini app'da o'zingiz chizing.",
                                    reply_markup=InlineKeyboardMarkup(inline_keyboard=[self._editor_btn()]) if self._editor_btn() else None)
                return
            self._cleanup(chat_id)
            self.sess[chat_id] = {"door": door, "tracks": tracks, "dir": tmp, "asked": set(), "t": time.time()}
            tmp = None
            frame = max(frames, key=lambda x: x[0])[1]
            jpg = draw_door(frame, door, [t for t in tracks if len(t.pts) >= 4])
            conf = int(door["confidence"] * 100)
            text = (f"🚪 {len(recs)} ta yozuvni tahlil qildim, {door['tracks']} ta odam izi topildi.\n\n"
                    "Eshik shu yerda deb hisobladim (<b>yashil chiziq</b>), strelka — <b>uy ichkarisi</b>.\n"
                    f"Ishonch: {conf}%")
            if door["confidence"] < 0.5:
                text += "\n⚠️ Ishonch past: yozuvlarda aniq bir eshik ko'rinmadi. O'zingiz chizganingiz ma'qul."
            kb = [[InlineKeyboardButton(text="✅ Eshik to'g'ri", callback_data="door:ok"),
                   InlineKeyboardButton(text="❌ Noto'g'ri", callback_data="door:no")]]
            if self._editor_btn():
                kb.append(self._editor_btn())
            await msg.delete()
            await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "eshik.jpg"), caption=text, parse_mode="HTML",
                                      reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
        except Exception as e:
            log.exception("eshikni o'rganish xatosi")
            await msg.edit_text(f"❌ Xato: {e}")
        finally:
            self.busy = False
            if tmp:
                shutil.rmtree(tmp, ignore_errors=True)

    async def ask_example(self, chat_id):
        """Eshikdan o'tgan bitta odamni ko'rsatib, yo'nalishni so'raydi."""
        s = self.sess.get(chat_id)
        if not s:
            return False
        door = s["door"]
        for kind, tr in examples(s["tracks"], door):
            if kind in s["asked"]:
                continue
            jpg = await asyncio.to_thread(example_strip, tr, door)
            if not jpg:
                continue
            s["asked"].add(kind)
            word = "UYGA KIRDI" if kind == "in" else "UYDAN CHIQDI"
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text="✅ Ha, to'g'ri", callback_data="door:yes"),
                InlineKeyboardButton(text="↔️ Yo'q, teskari", callback_data="door:flip")]])
            await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "misol.jpg"),
                                      caption=f"1 → 2 → 3: bu odam <b>{word}</b> deb hisobladim. To'g'rimi?",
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
            else:
                text = ("🚪 Eshik hali sozlanmagan — shuning uchun hozircha \"odam ko'rindi\" deb xabar beraman.\n\n"
                        "SD-kartadagi so'nggi yozuvlardan odamlar qayerdan kirib-chiqishini o'rganib, "
                        "eshikni o'zim topaman, keyin sizdan to'g'rimi deb so'rayman.")
            kb = [[InlineKeyboardButton(text="🔍 SD yozuvlardan o'rganish", callback_data="door:learn")]]
            if self._editor_btn():
                kb.append(self._editor_btn())
            if d and d.get("line"):
                kb.append([InlineKeyboardButton(text="🗑 Eshikni o'chirish", callback_data="door:del")])
            await m.answer(text, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

        @dp.callback_query(F.data == "door:learn", admin_filter)
        async def door_learn(cb: CallbackQuery):
            if self.busy:
                await cb.answer("Tahlil allaqachon ketyapti", show_alert=True)
                return
            await cb.answer("Boshlandi")
            asyncio.create_task(self.learn(cb.message.chat.id))

        @dp.callback_query(F.data == "door:ok", admin_filter)
        async def door_ok(cb: CallbackQuery):
            s = self.sess.get(cb.message.chat.id)
            if not s:
                await cb.answer("Natija eskirgan, qaytadan /eshik", show_alert=True)
                return
            await self.store.set("door", dict(s["door"]))
            await cb.answer("Saqlandi")
            await cb.message.edit_reply_markup(reply_markup=None)
            if not await self.ask_example(cb.message.chat.id):
                await self.finish(cb.message.chat.id, "✅ Eshik saqlandi. Yozuvlarda eshikdan o'tgan aniq misol "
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
            await self.finish(chat, "✅ Tayyor! Eshik va yo'nalish saqlandi. Endi kim uyga kirsa yoki chiqsa, "
                                    "rasm bilan xabar beraman.")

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
            await cb.answer("O'chirildi")
            await cb.message.edit_text("🗑 Eshik o'chirildi. Endi \"odam ko'rindi\" deb xabar beraman.")

"""Bot: kirdi/chiqdi xabarlari, "Bu kim?" bilan yuz o'rgatish, video, yo'nalishni tuzatish."""

import asyncio
import logging
import os
import re
import time

from aiogram import F
from aiogram.filters import Command
from aiogram.types import (BufferedInputFile, CallbackQuery, ForceReply, InlineKeyboardButton,
                           InlineKeyboardMarkup, Message)

from .presence import Frigate, PresenceWatcher, caption, fmt_time

log = logging.getLogger("presence.bot")
NAME_RE = re.compile(r"^[\w ʻʼ'‘’\-]{1,30}$", re.UNICODE)


class PresenceBot:
    def __init__(self, bot, store, settings, hub=None):
        self.bot, self.store = bot, store
        self.frigate = Frigate(settings.frigate_url)
        self.watcher = PresenceWatcher(self.frigate, store, self.send, self.remind)
        self.doorwatch = None
        self.local = self.local_task = None
        if hub is not None:
            from .doorwatch import DoorWatch
            self.doorwatch = DoorWatch(hub, store, self.door_visibility)
            hub.doorwatch = self.doorwatch
            if os.getenv("DOOR_LOCAL", "1") != "0":
                from .doorlive import LiveDoor
                self.local = LiveDoor(hub, self.watcher)
        self.ask_name = {}       # chat_id -> {"eid":..., "t":...}
        self.ask_photo = {}      # chat_id -> {"name":..., "eid":..., "t":...}

    def status(self):
        state = "ulangan" if self.watcher.ok else "aloqa yo'q yoki ulanyapti"
        door = self.watcher.door
        if not door:
            mode = "sozlanmagan"
        elif door.get("visible") is False:
            mode = "ko'rinmayapti, kuzatuv to'xtagan"
        elif self.local and self.local.hub.door_monitor:
            live = time.time() - self.local.last_frame < 3
            mode = "mahalliy AI ishlayapti" if live else "mahalliy AI kadr kutyapti"
        else:
            mode = "Frigate orqali"
        return f"Frigate: {state}\nEshik: {mode}"

    def start(self):
        self.watcher.start()
        if self.doorwatch:
            self.doorwatch.start()
        if self.local:
            self.local_task = asyncio.create_task(self.local.run())

    async def stop(self):
        if self.local_task:
            self.local_task.cancel()
            await asyncio.gather(self.local_task, return_exceptions=True)
        if self.doorwatch:
            await self.doorwatch.stop()
        await self.watcher.stop()

    # ---------------------------------------------------------------- xabar yuborish
    def _kb(self, kind, eid, name, label="person"):
        row = [InlineKeyboardButton(text="🎥 Video", callback_data=f"vid:{eid}")]
        if label == "person":
            row.insert(0, InlineKeyboardButton(text="✏️ Bu boshqa odam" if name else "👤 Bu kim?",
                                               callback_data=f"who:{eid}"))
        rows = [row]
        if kind in ("in", "out"):
            rows.append([InlineKeyboardButton(text="↔️ Yo'nalish noto'g'ri", callback_data=f"dir:{eid}:{kind}")])
        return InlineKeyboardMarkup(inline_keyboard=rows)

    async def send(self, kind, ev, name, jpg):
        label = ev.get("label", "person")
        text = caption(kind, name, ev.get("crossing_time") or ev.get("start_time") or time.time(), label)
        if ev.get("inferred"):
            text += "\nTaxmin: odam izi ostona yonida boshlandi yoki tugadi."
        kb = self._kb(kind, ev["id"], name, label) if ev.get("id") else None
        if not ev.get("id"):
            text = text.replace("Begona odam", "Odam") + "\nKamera tahlili (Frigate tasdig'isiz)."
        elif jpg:
            text += "\nYashil chiziq — ostona. To'q sariq doira — o'tish paytidagi iz."
        else:
            text += "\nO'tish kadri topilmadi. «🎥 Video» orqali yozuvni tekshiring."
        for uid in self.store.all_admin_ids():
            try:
                if jpg:
                    await self.bot.send_photo(uid, BufferedInputFile(jpg, "kamera.jpg"), caption=text,
                                              parse_mode="HTML", reply_markup=kb)
                else:
                    await self.bot.send_message(uid, text, parse_mode="HTML", reply_markup=kb)
            except Exception as e:
                log.warning("xabar yuborilmadi (%s): %s", uid, e)

    async def door_visibility(self, visible: bool):
        text = ("✅ Eshik yana kadrda — kirdi/chiqdi kuzatuvi davom etmoqda." if visible else
                "📷 Kamera burilgan — eshik kadrda ko'rinmayapti. Kirdi/chiqdi xabarlari vaqtincha to'xtadi.\n"
                "Kamerani eshik tomonga qaytaring (mini app → burish) — eshikni o'zim qayta topaman.")
        for uid in self.store.owner_ids():
            try:
                await self.bot.send_message(uid, text)
            except Exception as e:
                log.warning("xabar yuborilmadi (%s): %s", uid, e)

    async def remind(self):
        for uid in self.store.owner_ids():
            try:
                await self.bot.send_message(
                    uid, "🚪 Kamerada harakat bor, lekin eshik hali sozlanmagan — shuning uchun kim kirib-chiqqanini "
                         "aniqlay olmayapman (ko'chadagi odamlar haqida xabar bermayman).\n\n"
                         "Sozlash: /eshik — yoki kimdir eshikdan o'tgan vaqtni ayting: /tekshir 14:08 14:10")
            except Exception as e:
                log.warning("eslatma yuborilmadi (%s): %s", uid, e)

    # ---------------------------------------------------------------- ishlovchilar
    def register(self, dp, admin_filter):
        @dp.callback_query(F.data.startswith("who:"), admin_filter)
        async def who(cb: CallbackQuery):
            eid = cb.data.split(":", 1)[1]
            self.ask_name[cb.message.chat.id] = {"eid": eid, "t": time.time()}
            await cb.answer()
            await cb.message.answer("Bu odam kim? Ismini yozing (masalan: <b>Ali</b>).\n"
                                    "Bekor qilish: /bekor", parse_mode="HTML",
                                    reply_markup=ForceReply(input_field_placeholder="Ism"))

        @dp.message(Command("bekor"), admin_filter)
        async def cancel(m: Message):
            self.ask_name.pop(m.chat.id, None)
            self.ask_photo.pop(m.chat.id, None)
            await m.answer("Bekor qilindi.")

        @dp.message(F.text & ~F.text.startswith("/"), admin_filter,
                    lambda m: m.chat.id in self.ask_name and time.time() - self.ask_name[m.chat.id]["t"] < 900)
        async def got_name(m: Message):
            req = self.ask_name.pop(m.chat.id)
            name = " ".join(m.text.split()).strip()
            if not NAME_RE.match(name):
                self.ask_name[m.chat.id] = req
                await m.answer("Ism faqat harf va raqamlardan iborat bo'lsin (30 belgigacha). Qayta yozing:")
                return
            wait = await m.answer(f"⏳ {name} yuzini o'rganyapman…")
            try:
                ok = await self.frigate.train_from_event(name, req["eid"])
            except Exception as e:
                log.warning("o'rgatish xatosi: %s", e)
                ok = False
            if ok:
                await self.frigate.set_sub_label(req["eid"], name)
                await wait.edit_text(f"✅ Eslab qoldim: endi <b>{name}</b> taniladi.\n"
                                     "Aniqroq bo'lishi uchun uning yuzi aniq ko'ringan 2–3 ta rasmini ham "
                                     f"yuborsangiz bo'ladi: /yuz {name}", parse_mode="HTML")
            else:
                self.ask_photo[m.chat.id] = {"name": name, "eid": req["eid"], "t": time.time()}
                await wait.edit_text(f"Bu kadrda yuz aniq ko'rinmadi. <b>{name}</b>ning yuzi aniq ko'ringan "
                                     "rasmini shu yerga yuboring.", parse_mode="HTML")

        @dp.message(Command("yuz"), admin_filter)
        async def add_face_cmd(m: Message):
            name = " ".join((m.text or "").split()[1:]).strip()
            if not NAME_RE.match(name or ""):
                await m.answer("Foydalanish: /yuz Ism — keyin shu odamning yuzi aniq ko'ringan rasmini yuboring.")
                return
            self.ask_photo[m.chat.id] = {"name": name, "eid": None, "t": time.time()}
            await m.answer(f"<b>{name}</b>ning yuzi aniq ko'ringan rasmini yuboring (bir nechtasini ketma-ket "
                           "yuborsangiz ham bo'ladi). Tugatish: /bekor", parse_mode="HTML")

        @dp.message(F.photo, admin_filter,
                    lambda m: m.chat.id in self.ask_photo and time.time() - self.ask_photo[m.chat.id]["t"] < 1800)
        async def got_photo(m: Message):
            req = self.ask_photo[m.chat.id]
            req["t"] = time.time()
            f = await self.bot.download(m.photo[-1])
            if await self.frigate.register_image(req["name"], f.read()):
                if req.get("eid"):
                    await self.frigate.set_sub_label(req["eid"], req["name"])
                await m.answer(f"✅ {req['name']} uchun rasm qo'shildi. Yana yuborishingiz mumkin yoki /bekor.")
            else:
                await m.answer("Bu rasmda yuz topilmadi. Yuz kattaroq va aniqroq ko'rinadigan rasm yuboring.")

        @dp.callback_query(F.data.startswith("vid:"), admin_filter)
        async def video(cb: CallbackQuery):
            eid = cb.data.split(":", 1)[1]
            await cb.answer("Video tayyorlanmoqda…")
            data = await self.frigate.clip(eid, wait=40)
            if not data:
                await cb.message.answer("Bu voqea videosi hali tayyor emas yoki saqlanmagan.")
                return
            if len(data) > 49 * 1024 * 1024:
                await cb.message.answer("Video juda katta (50 MB dan ortiq).")
                return
            await self.bot.send_video(cb.message.chat.id, BufferedInputFile(data, "voqea.mp4"),
                                      supports_streaming=True)

        @dp.callback_query(F.data.startswith("dir:"), admin_filter)
        async def wrong_dir(cb: CallbackQuery):
            _, eid, kind = cb.data.split(":", 2)
            door = dict(self.store.get("door") or {})
            if not door.get("line"):
                await cb.answer("Eshik hali sozlanmagan", show_alert=True)
                return
            door["wrong"] = int(door.get("wrong", 0)) + 1
            flipped = False
            if not door.get("confirmed") or door["wrong"] >= 2:   # tasdiqlangan bo'lsa — 2 ta shikoyatdan keyin
                door["inside"] = -int(door.get("inside", 1))
                door["wrong"], door["confirmed"] = 0, False
                flipped = True
            await self.store.set("door", door)
            if flipped:
                await cb.answer("Yo'nalish almashtirildi", show_alert=False)
                await cb.message.answer("↔️ Tushundim, kirish va chiqish yo'nalishini almashtirdim. "
                                        "Keyingi xabarlar shunga ko'ra keladi.")
            else:
                await cb.answer("Qayd etildi. Yana bir marta noto'g'ri bo'lsa, yo'nalishni almashtiraman.",
                                show_alert=True)

        @dp.message(Command("odamlar"), admin_filter)
        async def people(m: Message):
            try:
                faces = await self.frigate.faces()
            except Exception:
                await m.answer("Frigate bilan aloqa yo'q.")
                return
            names = sorted(k for k in faces if k != "train")
            pres = self.store.get("presence", {})
            if not names:
                await m.answer("Hali hech kim tanishtirilmagan. Begona odam haqidagi xabarda "
                               "«👤 Bu kim?» tugmasini bosing yoki /yuz Ism buyrug'idan foydalaning.")
                return
            lines = ["<b>Tanish odamlar</b>"]
            for n in names:
                p = pres.get(n)
                where = ""
                if p:
                    where = (" — 🏠 uyda" if p["state"] == "in" else " — 🚶 tashqarida") + f" ({fmt_time(p['at'])} dan)"
                lines.append(f"• {n} ({len(faces[n])} rasm){where}")
            await m.answer("\n".join(lines), parse_mode="HTML")

"""Telegram bot (aiogram 3): mini app tugmasi, rasm, video klip, holat."""

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import BaseFilter, Command, CommandObject
from aiogram.types import (BufferedInputFile, CallbackQuery, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo)

log = logging.getLogger("bot")
VIDEO_MAX_MIN = 15          # /video 14:43 14:45 — eng uzun oraliq (Telegram: 50 MB gacha)


class Notifier:
    """Bot orqali foydalanuvchiga rasm/video yuborish (web.py ham ishlatadi)."""

    def __init__(self, bot: Bot, hub):
        self.bot, self.hub = bot, hub

    async def send_photo(self, chat_id: int, jpg: bytes, caption: str = ""):
        await self.bot.send_photo(chat_id, BufferedInputFile(jpg, "kamera.jpg"), caption=caption)

    async def send_clip(self, chat_id: int, seconds: int):
        msg = await self.bot.send_message(chat_id, f"🎥 {seconds} soniyalik video yozilmoqda…")
        path = None
        try:
            path = await self.hub.record_clip(seconds)
            if not path:
                await msg.edit_text("❌ Kameradan video kelmadi. Keyinroq urinib ko'ring.")
                return
            await self.bot.send_video(chat_id, FSInputFile(path), caption="🎥 Kamera",
                                      supports_streaming=True)
            await msg.delete()
        except Exception as e:
            log.exception("klip xatosi")
            await msg.edit_text(f"❌ Xato: {type(e).__name__}")
        finally:
            if path and os.path.exists(path):
                os.remove(path)


    async def send_sd_clip(self, chat_id: int, sd, rec, at: int, seconds: int):
        import time as _t
        when = _t.strftime("%d.%m %H:%M:%S", _t.gmtime(at))
        msg = await self.bot.send_message(chat_id, f"💾 SD-kartadan {when} dan {seconds} s yuklanmoqda…")
        path = None
        try:
            path = await asyncio.to_thread(sd.clip, rec, at, seconds)
            if not path:
                await msg.edit_text("❌ Yozuvdan video olinmadi.")
                return
            if os.path.getsize(path) > 49 * 1024 * 1024:
                await msg.edit_text("❌ Video 50 MB dan katta - qisqaroq qism tanlang.")
                return
            await self.bot.send_video(chat_id, FSInputFile(path, filename=f"sd_{when}.mp4"),
                                      caption=f"💾 SD-karta: {when}", supports_streaming=True)
            await msg.delete()
        except Exception as e:
            log.exception("SD klip xatosi")
            await msg.edit_text(f"❌ Xato: {e}")
        finally:
            if path and os.path.exists(path):
                os.remove(path)


class IsAdmin(BaseFilter):
    def __init__(self, store):
        self.store = store

    async def __call__(self, event) -> bool:
        return bool(event.from_user) and self.store.is_admin(event.from_user.id)


def build_bot(settings, hub, store):
    bot = Bot(settings.bot_token)
    dp = Dispatcher()
    notifier = Notifier(bot, hub)
    allowed = IsAdmin(store)

    def webapp_kb():
        if not settings.public_url:
            return None
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="📹 Kamerani ochish", web_app=WebAppInfo(url=settings.public_url + "/"))]])

    def request_kb():
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="🙋 Adminlikni so'rash", callback_data="req_admin")]])

    async def notify_owners_request(user):
        uid = user.id
        name = (user.full_name or "").strip() or str(uid)
        uname = f" (@{user.username})" if user.username else ""
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="✅ Tasdiqlash", callback_data=f"adm_ok:{uid}"),
            InlineKeyboardButton(text="❌ Rad etish", callback_data=f"adm_no:{uid}")]])
        text = (f"🙋 <b>Adminlik so'rovi</b>\n\n{name}{uname}\nID: <code>{uid}</code>\n\n"
                "Tasdiqlasangiz, u ham botdan va kameradan foydalana oladi.")
        for oid in store.owner_ids():
            try:
                await bot.send_message(oid, text, reply_markup=kb, parse_mode="HTML")
            except Exception as e:
                log.warning("egaga xabar yuborilmadi (%s): %s", oid, e)

    @dp.message(Command("id"))
    async def my_id(m: Message):
        await m.answer(f"Sizning Telegram ID: <code>{m.from_user.id}</code>\n"
                       "Uni Railway'dagi ALLOWED_USER_IDS ga qo'shing.", parse_mode="HTML")

    @dp.message(Command("start"), allowed)
    async def start(m: Message):
        text = ("Salom! Bu DOM kamerasi boti.\n\n"
                "📹 Mini app: jonli video, ovoz, gaplashish, burish, chiroq,\n"
                "   SD-kartadagi yozuvlar - pastdagi tugma\n"
                "/rasm - hozirgi kadr\n"
                "/video 30 - hozirdan 30 soniyalik video\n"
                "/video 14:43 14:45 - shu vaqtdagi yozuv\n"
                "/tekshir 14:43 14:45 - bugun kim kirdi/chiqdi (AI)\n"
                "/tekshir 14:43 14:45 21.12 - sanani oxirida yozing yoki kecha deb kiriting\n"
                "/holat - ulanish holati")
        kb = webapp_kb()
        if kb is None:
            text += "\n\n⚠️ PUBLIC_URL topilmadi: Railway'da Networking > Generate Domain qiling."
        await m.answer(text, reply_markup=kb)

    @dp.message(Command("start"))
    async def start_guest(m: Message):
        if store.is_pending(m.from_user.id):
            await m.answer("⏳ So'rovingiz yuborilgan. Admin tasdiqlashini kuting.")
        else:
            await m.answer("Salom! Bu DOM kamerasi boti.\n\nU yopiq — faqat adminlar foydalana oladi. "
                           "Adminlik so'rasangiz, asosiy adminga xabar boradi va u tasdiqlashi mumkin.",
                           reply_markup=request_kb())

    @dp.callback_query(F.data == "req_admin")
    async def req_admin(cb: CallbackQuery):
        u = cb.from_user
        if store.is_admin(u.id):
            await cb.answer("Siz allaqachon adminsiz ✅", show_alert=True)
            return
        if store.is_pending(u.id):
            await cb.answer("So'rovingiz allaqachon yuborilgan ⏳", show_alert=True)
            return
        await store.add_pending(u.id, (u.full_name or "").strip() or str(u.id))
        await notify_owners_request(u)
        try:
            await cb.message.edit_text("✅ So'rov yuborildi. Admin tasdiqlashini kuting.")
        except Exception:
            pass
        await cb.answer("So'rov yuborildi")

    @dp.callback_query(F.data.startswith("adm_ok:"))
    async def adm_ok(cb: CallbackQuery):
        if not store.is_owner(cb.from_user.id):
            await cb.answer("Faqat asosiy admin tasdiqlaydi", show_alert=True)
            return
        uid = int(cb.data.split(":")[1])
        name = await store.approve(uid, by=cb.from_user.id)
        await cb.message.edit_text(f"✅ Tasdiqlandi: {name or uid} (ID {uid}) endi admin.")
        try:
            await bot.send_message(uid, "✅ Adminlik tasdiqlandi! Endi botdan va kameradan foydalana olasiz.",
                                   reply_markup=webapp_kb())
            await bot.send_message(uid, "Boshlash uchun /start bosing.")
        except Exception as e:
            log.warning("yangi adminga xabar yuborilmadi (%s): %s", uid, e)
        await cb.answer("Tasdiqlandi")

    @dp.callback_query(F.data.startswith("adm_no:"))
    async def adm_no(cb: CallbackQuery):
        if not store.is_owner(cb.from_user.id):
            await cb.answer("Faqat asosiy admin rad etadi", show_alert=True)
            return
        uid = int(cb.data.split(":")[1])
        await store.reject(uid)
        await cb.message.edit_text(f"❌ Rad etildi (ID {uid}).")
        try:
            await bot.send_message(uid, "❌ Adminlik so'rovingiz rad etildi.")
        except Exception:
            pass
        await cb.answer("Rad etildi")

    @dp.message(Command("rasm"), allowed)
    async def photo(m: Message):
        wait = await m.answer("📸 Kameraga ulanmoqda…")
        jpg = await hub.snapshot()
        if jpg:
            await notifier.send_photo(m.chat.id, jpg)
            await wait.delete()
        else:
            await wait.edit_text("❌ Kameradan kadr kelmadi. /holat ni tekshiring.")

    @dp.message(Command("video"), allowed)
    async def video(m: Message, command: CommandObject):
        args = (command.args or "").strip()
        if ":" in args:                                  # /video 14:43 14:45 — shu vaqt yozuvi
            from .door_bot import RANGE_HELP, parse_range, range_minutes
            from .presence import TZ
            from datetime import date as _date, datetime as _dt
            try:
                d, a, b = parse_range(args, _dt.now(TZ).date() if TZ else _date.today())
                if not 0 < range_minutes(a, b) <= VIDEO_MAX_MIN:
                    raise ValueError
            except (ValueError, TypeError):
                await m.answer(RANGE_HELP.format(cmd="video", mins=VIDEO_MAX_MIN), parse_mode="HTML")
                return
            asyncio.create_task(door_bot.send_range(m.chat.id, d, a, b))
            return
        try:
            sec = int(args or 30)
        except ValueError:
            sec = 30
        await notifier.send_clip(m.chat.id, min(max(sec, 3), settings.clip_max_sec))

    @dp.message(Command("holat"), allowed)
    async def status(m: Message):
        s = hub.status()
        monitoring = presence.status() if presence else "Eshik: FRIGATE_URL sozlanmagan"
        await m.answer(
            f"Rejim: {s['mode']}{' (DEMO kamera)' if s['fake'] else ''}\n"
            f"Oqim: {'yoqilgan' if s['running'] else 'o`chiq (hech kim ko`rmayapti)'}\n"
            f"Ulangan: {'✅' if s['connected'] else '❌'}\n"
            f"Codec: {s['codec']}  O'lcham: {s['size']}  FPS: {s['fps']}\n"
            f"Trafik (shu sessiya): {s['traffic_mb']} MB\n"
            f"Ovoz kadrlari: {s['audio_frames']}\n"
            f"Qayta ulanishlar: {s['reconnects']}\n"
            f"Oxirgi xato: {s['last_error'] or '-'}\n{monitoring}")

    presence = None
    if getattr(settings, "frigate_url", None):            # Frigate ulangan: kirdi/chiqdi xabarlari
        from .presence_bot import PresenceBot
        presence = PresenceBot(bot, store, settings, hub)
        presence.register(dp, allowed)
    notifier.presence = presence

    from .door_bot import DoorBot                        # /eshik — eshikni SD yozuvlardan o'rganish
    door_bot = DoorBot(bot, store, hub, settings, presence.frigate if presence else None)
    door_bot.register(dp, allowed)

    @dp.message()
    async def other(m: Message):
        if m.from_user and store.is_admin(m.from_user.id):
            await start(m)
        elif m.from_user and store.is_pending(m.from_user.id):
            await m.answer("⏳ So'rovingiz yuborilgan. Admin tasdiqlashini kuting.")
        else:
            await m.answer("⛔ Bu yopiq bot. Adminlik so'rasangiz, asosiy adminga xabar boradi.",
                           reply_markup=request_kb())

    async def on_startup():
        if presence:
            presence.start()
            log.info("Frigate kuzatuvi yoqildi: %s", settings.frigate_url)
        if settings.public_url:
            try:
                await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                    text="Kamera", web_app=WebAppInfo(url=settings.public_url + "/")))
            except Exception as e:
                log.warning("menu tugmasi o'rnatilmadi: %s", e)

    async def on_shutdown():
        if presence:
            await presence.stop()

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)
    return bot, dp, notifier

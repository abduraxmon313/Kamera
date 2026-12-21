"""Telegram bot (aiogram 3): mini app tugmasi, rasm, video klip, holat."""

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command, CommandObject
from aiogram.types import (BufferedInputFile, FSInputFile, InlineKeyboardButton,
                           InlineKeyboardMarkup, MenuButtonWebApp, Message, WebAppInfo)

log = logging.getLogger("bot")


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


def build_bot(settings, hub):
    bot = Bot(settings.bot_token)
    dp = Dispatcher()
    notifier = Notifier(bot, hub)
    allowed = F.from_user.id.in_(settings.allowed_users)

    def webapp_kb():
        if not settings.public_url:
            return None
        return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
            text="📹 Kamerani ochish", web_app=WebAppInfo(url=settings.public_url + "/"))]])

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
                "/video 30 - 30 soniyalik video\n"
                "/holat - ulanish holati")
        kb = webapp_kb()
        if kb is None:
            text += "\n\n⚠️ PUBLIC_URL topilmadi: Railway'da Networking > Generate Domain qiling."
        await m.answer(text, reply_markup=kb)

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
        try:
            sec = int(command.args or 30)
        except ValueError:
            sec = 30
        await notifier.send_clip(m.chat.id, min(max(sec, 3), settings.clip_max_sec))

    @dp.message(Command("holat"), allowed)
    async def status(m: Message):
        s = hub.status()
        await m.answer(
            f"Rejim: {s['mode']}{' (DEMO kamera)' if s['fake'] else ''}\n"
            f"Oqim: {'yoqilgan' if s['running'] else 'o`chiq (hech kim ko`rmayapti)'}\n"
            f"Ulangan: {'✅' if s['connected'] else '❌'}\n"
            f"Codec: {s['codec']}  O'lcham: {s['size']}  FPS: {s['fps']}\n"
            f"Trafik (shu sessiya): {s['traffic_mb']} MB\n"
            f"Ovoz kadrlari: {s['audio_frames']}\n"
            f"Qayta ulanishlar: {s['reconnects']}\n"
            f"Oxirgi xato: {s['last_error'] or '-'}")

    @dp.message()
    async def other(m: Message):
        if m.from_user and m.from_user.id in settings.allowed_users:
            await start(m)
        else:
            await m.answer("⛔ Ruxsat yo'q. /id buyrug'i bilan ID'ingizni bilib, egasiga yuboring.")

    async def on_startup():
        if settings.public_url:
            try:
                await bot.set_chat_menu_button(menu_button=MenuButtonWebApp(
                    text="Kamera", web_app=WebAppInfo(url=settings.public_url + "/")))
            except Exception as e:
                log.warning("menu tugmasi o'rnatilmadi: %s", e)

    dp.startup.register(on_startup)
    return bot, dp, notifier

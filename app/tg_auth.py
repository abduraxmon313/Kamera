"""
Telegram Mini App initData tekshiruvi (rasmiy algoritm):
https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app

Mini app URL'i internetda ochiq bo'ladi, shuning uchun HAR BIR so'rov Telegram
imzosi bilan tekshiriladi va foydalanuvchi ALLOWED_USER_IDS ro'yxatida bo'lishi shart.
"""

import hashlib
import hmac
import json
import time
from typing import Optional
from urllib.parse import parse_qsl


def verify_init_data(init_data: str, bot_token: str, max_age: int = 86400) -> Optional[dict]:
    """To'g'ri bo'lsa Telegram user dict'ini qaytaradi, aks holda None."""
    if not init_data:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    received = pairs.pop("hash", None)
    if not received:
        return None
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, received):
        return None
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            return None
        return json.loads(pairs.get("user", "null"))
    except (ValueError, TypeError):
        return None


def sign_init_data(user: dict, bot_token: str, auth_date: Optional[int] = None) -> str:
    """Faqat testlar uchun: Telegram kabi imzolangan initData yasaydi."""
    from urllib.parse import urlencode
    pairs = {"auth_date": str(auth_date or int(time.time())), "user": json.dumps(user)}
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    return urlencode(pairs)

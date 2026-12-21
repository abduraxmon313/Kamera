# Kamera — V380 Pro 4G kamera uchun Telegram bot + Mini App

V380 Pro ilovasining o'rniga Telegram ichidagi mini app: jonli video, ovoz,
gaplashish, kamerani burish, chiroq va SD-kartadagi yozuvlar.
Kamera yoniga kompyuter kerak emas, port ochish kerak emas: server V380 buluti
orqali xuddi V380 Pro ilovasi kabi ulanadi.

## Imkoniyatlar

| Funksiya | Qayerda |
|---|---|
| Jonli video (HD yoki past sifat) | Mini app → 📹 Jonli |
| Kameradagi ovozni tinglash | 🔇/🔊 tugmasi |
| Gaplashish (telefon mikrofoni → kamera karnayi) | 🎤 tugmani bosib turing |
| Kamerani burish (PTZ) | ▲ ◀ ▶ ▼ ni bosib turing |
| Chiroq: yoq / o'chir / avto | 💡 Chiroq |
| Rasm, 30 s video → chatga | 📸, 🎥 tugmalari yoki `/rasm`, `/video 30` |
| SD-karta: kun tanlash, 24 soatlik vaqt chizig'i | 💾 SD-karta |
| SD-karta ijrosi: istalgan joydan, 1×–32×, ±10 s | 💾 SD-karta → ▶ |
| SD-kartadan MP4 yuklab olish (30 s – 5 daq) → chatga | ⬇ tugmasi |
| Faqat ruxsat berilgan Telegram foydalanuvchilar | `ALLOWED_USER_IDS` |
| Uzilsa avtomatik qayta ulanish | avtomatik |

**Muhim:** bu V380 ning rasmiy API'si emas. Protokol ochiq manbali
[cimplesid/v380-mac](https://github.com/cimplesid/v380-mac) (MIT) dan Python'ga
ko'chirilgan va soxta kamera bilan 48 ta avtomatik testda sinalgan,
lekin **sizning haqiqiy kamerangizda hali sinalmagan**.

## Kerakli narsalar (faqat 4 ta)

| Nima | Qayerdan | Railway'dagi nomi |
|---|---|---|
| Kamera raqami | V380 Pro → kamera ro'yxatida "DOM" tagidagi raqam | `V380_DEVICE_ID` |
| **Kamera** paroli | V380 Pro → DOM → Settings → **Password** (bilmasangiz shu yerda yangisini qo'ying) | `V380_PASSWORD` |
| Bot tokeni | Telegram → @BotFather → `/newbot` | `BOT_TOKEN` |
| Telegram ID'ingiz | botga `/id` yozing | `ALLOWED_USER_IDS` |

V380 Pro **akkaunti** (telefon/email va uning paroli) kerak emas.

## Railway'ga joylash

1. [railway.com](https://railway.com) → GitHub bilan kiring → **New Project → Deploy from GitHub repo → Kamera**.
2. Servis → **Settings → Networking → Generate Domain**.
3. **Variables** ga yuqoridagi 4 ta qiymatni kiriting (ID'ingizni bilmasangiz `ALLOWED_USER_IDS=1` qo'ying).
4. 2–3 daqiqa kuting. Botga `/id` yozing → chiqqan raqamni `ALLOWED_USER_IDS` ga qo'ying.
5. Botga `/start` → **📹 Kamerani ochish**.

Kamerasiz sinash: `V380_*` o'rniga `FAKE_CAMERA=h264` qo'ying — mini app soxta video,
ovoz va SD-yozuvlar bilan ishlaydi.

Qo'shimcha sozlamalar `.env.example` faylida (HD/past sifat, kadr tezligi va h.k.).

## Ishlamasa

Botga `/holat` yozing — oxirgi xato yoziladi:

| Xato | Nima qilish |
|---|---|
| `Kamera paroli noto'g'ri` | V380 Pro → DOM → Settings → Password dagi parolni `V380_PASSWORD` ga yozing |
| `Kamera ID raqami noto'g'ri` | `V380_DEVICE_ID` ni tekshiring |
| `kamera oflayn yoki parol noto'g'ri` | V380 bulut relay'i noto'g'ri parolni ham shu kod (1002) bilan qaytaradi. Avval V380 Pro → kamera ⚙ → Password → **Change Device Password** orqali yangi parol (15 belgigacha) qo'yib, uni `V380_PASSWORD` ga yozing. Shundan keyin ham chiqsa — kamerada 4G internet bormi, V380 Pro'da onlaynmi? |
| `dispatch xatosi` / `relay topilmadi` | Server V380 bulutiga chiqa olmayapti |
| `SD qidiruv rad etildi` | Kamerada SD-karta yo'q yoki formatlanmagan |

Kompyuterda batafsil diagnostika (Windows, Python 3.11+):

```powershell
git clone https://github.com/abduraxmon313/Kamera
cd Kamera
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # faqat V380_DEVICE_ID ni yozing
python -m tools.set_password  # kamera parolini Windows'da xavfsiz saqlaydi
python -m tools.probe
```

`probe` relay → login → jonli video va ovoz → SD-karta ro'yxatini tekshiradi,
`logs/probe_*.json` ga hisobot yozadi (parolsiz). Kamerani burmaydi va sozlamalarni o'zgartirmaydi.

## SIM-karta trafigi

Har bir ko'rish kameraning 4G trafigini sarflaydi (HD da soatiga yuzlab MB bo'lishi mumkin;
aniq raqamni `/holat` va `probe` ko'rsatadi). Shuning uchun kamera faqat mini app ochiq bo'lganda
ulanadi va yopilgach 1 daqiqada uziladi. Trafikni kamaytirish: `V380_HD=0`.
SD-karta ijrosi ham trafik sarflaydi (yozuv kameradan 4G orqali o'qiladi).

## Xavfsizlik

- Mini app manzili internetda ochiq, lekin har bir so'rov Telegram imzosi bilan tekshiriladi
  va faqat `ALLOWED_USER_IDS` dagilar kira oladi.
- Parol faqat Railway Variables'da; logga yozilmaydi.
- V380 protokolining shifrlashi zaif (ilovadagi statik kalitlar) — kameraga kuchli parol qo'ying.

## Tuzilish

```
app/        bot (aiogram), mini app serveri (aiohttp), SD-karta xizmati, interfeys (static/index.html)
v380cam/    V380 relay protokoli: session.py (login, jonli, SD, gaplashish, PTZ), audio, dekoder, MP4
tools/      Windows diagnostika: probe, set_password
tests/      soxta V380 bulut va 48 ta avtomatik test:  python -m tests.test_all
```

## Litsenziyalar

Protokol: cimplesid/v380-mac (MIT) — `THIRD_PARTY_LICENSE_v380-mac.txt`;
avvalgi tadqiqot: j-bloggs/v380-4g-stream (MIT) — `THIRD_PARTY_LICENSE_v380-4g-stream.txt`.

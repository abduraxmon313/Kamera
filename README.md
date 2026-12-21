# Kamera — V380 Pro 4G kamera uchun Telegram bot + Mini App

V380 Pro 4G (SIM-kartali) kameradan V380 buluti orqali jonli video olib, uni
Telegram Mini App ichida ko'rsatadi. Bot rasm va video klip yuboradi.
Kamera yoniga kompyuter kerak emas: barcha ulanishlar serverdan V380 bulutiga
**chiquvchi** ulanishlar, shuning uchun kameraning lokal IP manzili (192.168.10.2)
ahamiyatga ega emas va hech qanday port ochish shart emas.

## Holat: nima ishlaydi, nima tekshirilmagan

| Funksiya | Holat |
|---|---|
| Bulutga login, shifrlangan oqimni ochish | ✅ kod tayyor, soxta serverda sinalgan · ⚠️ **haqiqiy kamerangizda hali sinalmagan** |
| H.264 (sizning kamerangiz) va H.265 | ✅ ikkalasi ham (upstream faqat H.265 ni bilardi) |
| Mini App'da jonli video | ✅ |
| Rasm (/rasm) va MP4 klip (/video 30) | ✅ chatga yuboriladi |
| Uzilganda avtomatik qayta ulanish | ✅ uzilish, internet yo'qligi, video to'xtab qolishi sinalgan |
| Faqat ruxsat berilgan Telegram ID'lar | ✅ Telegram imzosi (initData) har so'rovda tekshiriladi |
| Kamera xotira kartasidagi (SD) yozuvlarni ko'rish | ❌ hozircha yo'q (pastga qarang) |
| Kamera orqali gaplashish (ikki tomonlama audio) | ❌ hozircha yo'q (pastga qarang) |
| Odamni aniqlash, kirdi/chiqdi xabari | ⏳ keyingi bosqich |

**Eng muhim ogohlantirish:** bu loyiha V380 ning rasmiy API'si emas.
Protokol [j-bloggs/v380-4g-stream](https://github.com/j-bloggs/v380-4g-stream)
(MIT) loyihasidan olingan va qayta yozilgan. U sizning dasturiy ta'minot versiyangizda
(`AppKN_VAG1_V1.0.6.1_20240327`) va O'zbekistondagi bulut serverida ishlashi hali
amalda tekshirilmagan. Birinchi qadam — quyidagi diagnostika.

## 1-qadam: kamera bilan ishlashini tekshirish (Windows, 10 daqiqa)

Python 3.11 yoki 3.12 o'rnating (python.org, "Add to PATH" belgisini qo'ying). So'ng PowerShell'da:

```powershell
git clone https://github.com/abduraxmon313/Kamera
cd Kamera
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
notepad .env          # faqat V380_DEVICE_ID ni yozing
python -m tools.set_password    # qurilma parolini Windows Credential Manager'ga saqlaydi
python -m tools.probe           # diagnostika
```

`probe` bosqichma-bosqich ko'rsatadi: serverga TCP ulanish → register → login →
video oqim → codec, o'lcham, FPS, trafik (MB/soat, GB/kun) → birinchi kadrni
`snapshots/` papkasiga JPG qilib saqlaydi. Kamera sozlamalariga hech narsa yozmaydi.
Natija `logs/probe_*.json` ga yoziladi (parolsiz) — muammo bo'lsa shu faylni yuboring.

Kamerasiz sinab ko'rish: `python -m tools.probe --fake h264`

| `probe` natijasi | Ma'nosi |
|---|---|
| 3-qadamda `api` ga ulanmadi | Server IP noto'g'ri yoki bloklangan → "Serverni aniqlash" |
| 5-qadamda "login rad etildi" | Qurilma ID yoki **qurilma** paroli noto'g'ri |
| 6-qadamda "kadr kelmadi" | Kamera oflayn (V380 Pro'da tekshiring) yoki protokol farq qiladi |
| Kadrlar bor, JPG saqlandi | ✅ Ishlaydi — Railway'ga joylashingiz mumkin |

### Serverni aniqlash

Standart server `194.195.251.29`. Ulanmasa, V380 Pro ilovasi qaysi serverga
ulanayotganini ko'rish kerak: Android telefonga **PCAPdroid** (root shart emas)
o'rnating, faqat V380 Pro ilovasini kuzating, ilovada jonli videoni oching va
8089 / 8800 / 8900 portlariga ulanayotgan IP manzilni `V380_SERVER` ga yozing.

## 2-qadam: Railway'ga joylash

1. Telegram'da **@BotFather** → `/newbot` → token oling.
2. [railway.com](https://railway.com) → **New Project → Deploy from GitHub repo** → `Kamera`.
   Railway `Dockerfile` va `railway.json` ni o'zi topadi.
3. Servis → **Settings → Networking → Generate Domain** (Mini App uchun HTTPS manzil kerak).
4. **Variables** bo'limiga kiriting:

| O'zgaruvchi | Majburiy | Misol / izoh |
|---|---|---|
| `BOT_TOKEN` | ✅ | BotFather bergan token |
| `ALLOWED_USER_IDS` | ✅ | `123456789,987654321` — botga `/id` yozsangiz ID'ingizni aytadi |
| `V380_DEVICE_ID` | ✅ | V380 Pro'dagi qurilma raqami |
| `V380_PASSWORD` | ✅ | **qurilma** paroli (akkaunt paroli emas) |
| `V380_SERVER` | | bo'sh = `194.195.251.29` |
| `STREAM_MODE` | | `on_demand` (standart) yoki `always` |
| `IDLE_STOP_SEC` | | `60` — hech kim ko'rmasa shuncha soniyadan keyin uziladi |
| `MAX_FPS` / `MAX_WIDTH` / `JPEG_QUALITY` | | `8` / `1280` / `70` |
| `CLIP_MAX_SEC` | | `60` |
| `FAKE_CAMERA` | | `h264` — haqiqiy kamerasiz DEMO (bot va mini app'ni sinash uchun) |

5. Deploy tugagach botga `/start` → **📹 Kamerani ochish**.

Maslahat: avval `FAKE_CAMERA=h264` bilan joylab, bot va mini app ishlashini ko'ring,
keyin `FAKE_CAMERA` ni o'chirib, kamera ma'lumotlarini kiriting.

`ALLOWED_USER_IDS` ni bilmasangiz: uni vaqtincha `1` qilib joylang, botga `/id` yozing,
chiqqan raqamni qo'ying.

### Bot buyruqlari
- `/start` — Mini App tugmasi
- `/rasm` — hozirgi kadr
- `/video 30` — 30 soniyalik MP4 (3–60 s)
- `/holat` — ulanish, codec, FPS, trafik, xatolar
- `/id` — Telegram ID'ingiz

## SIM-karta trafigi — muhim

Kamera videoni 4G orqali bulutga yuboradi, ya'ni har bir ko'rish SIM-karta
trafigini sarflaydi. Sinovdagi taxmin: 640×360 da ~200 kbit/s ≈ **2 GB/kun**;
HD'da bundan bir necha barobar ko'p. Shuning uchun standart rejim `on_demand`:
kamera faqat mini app ochiq bo'lganda yoki rasm/video so'ralganda ulanadi.
Aniq raqamni `probe` ko'rsatadi. 24/7 AI tahlil (`always`) uchun cheksiz yoki
katta tarifli SIM kerak bo'ladi.

## Nega SD-karta yozuvlari va gaplashish hozircha yo'q

Upstream loyiha faqat **jonli video** buyruqlarini aniqlagan. SD-kartadagi
yozuvlarni ko'rish va mikrofon/karnay orqali gaplashish — protokolning boshqa
buyruqlari, ular ochiq manbalarda hujjatlashtirilmagan. Ularni qo'shish uchun
o'z telefoningizdagi V380 Pro trafigini o'rganish kerak bo'ladi va natija kafolatlanmaydi.
Hozircha o'rniga: `/video` bilan klip yozib olish mumkin. Keyingi bosqichda
server harakat/odam aniqlanganda o'zi klip yozib, botga yuboradi.

## Xavfsizlik

- Parol hech qachon logga, buyruq qatoriga yoki repo'ga yozilmaydi (`.env` `.gitignore` da).
- Mini App URL'i internetda ochiq, lekin har bir so'rov Telegram imzosi (HMAC, bot token bilan)
  orqali tekshiriladi va faqat `ALLOWED_USER_IDS` dagi foydalanuvchilar ko'ra oladi.
- Upstream'dagi RTSP server ishlatilmaydi (u 0.0.0.0 da parolsiz ochilardi).
- V380 protokolining shifrlashi zaif (statik kalitlar). Kamerangizga kuchli qurilma paroli qo'ying.

## Loyiha tuzilishi

```
app/            Telegram bot + Mini App serveri (Railway shu yerdan ishga tushadi)
  main.py       kirish nuqtasi: python -m app.main
  hub.py        bitta kamera ulanishini tomoshabinlar o'rtasida bo'lishadi, on_demand
  web.py        Mini App sahifasi, WebSocket jonli video, API
  bot.py        bot buyruqlari
  tg_auth.py    Telegram initData imzosini tekshirish
  static/index.html  Mini App interfeysi
v380cam/        V380 bulut protokoli (upstream asosida qayta yozilgan)
  cloud.py      register, login, oqim
  protocol.py   paketlarni yig'ish, shifrni ochish
  source.py     24/7 oqim: qayta ulanish, watchdog, statistika
  decoder.py    H.264/H.265 dekodlash (PyAV)
  recorder.py   MP4 (qayta kodlamasdan)
tools/          Windows'da diagnostika: probe, set_password
tests/          soxta V380 server va to'liq avtomatik test
```

Testlar (kamerasiz): `python -m tests.test_all` — 33 ta tekshiruv.

## Litsenziya

Protokol qismi j-bloggs/v380-4g-stream (MIT) asosida — `THIRD_PARTY_LICENSE_v380-4g-stream.txt`.

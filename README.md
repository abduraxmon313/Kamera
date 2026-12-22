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
| Istalgan vaqt yozuvi → chatga (Frigate yoki SD-karta, 15 daqiqagacha) | `/video 14:43 14:45`, `/video 21.12 14:43 14:45` |
| SD-karta: kun tanlash, 24 soatlik vaqt chizig'i | 💾 SD-karta |
| SD-karta ijrosi: istalgan joydan, 1×–32×, ±10 s | 💾 SD-karta → ▶ |
| SD-kartadan MP4 yuklab olish (30 s – 5 daq) → chatga | ⬇ tugmasi |
| Faqat ruxsat berilgan Telegram foydalanuvchilar | `ALLOWED_USER_IDS` |
| Uzilsa avtomatik qayta ulanish | avtomatik |
| **Kim uyga kirdi/chiqdi**, mashina kirdi/chiqdi — rasm bilan xabar (Frigate) | bot xabarlari |
| Vaqt oralig'idagi videoni AI bilan tekshirish | `/tekshir 14:08 14:10`, `/tekshir 14:08 14:10 21.12` |
| Begona odam → «👤 Bu kim?» → ism → keyingi safar taniydi | xabardagi tugma, `/yuz Ism` |
| Eshikni SD-karta yozuvlaridan o'rganish va tasdiqlash | `/eshik` |
| Eshikni qo'lda chizish | Mini app → Jonli → Eshik chizig'i |
| Kim uyda, kim tashqarida | `/odamlar` |
| Adminlik so'rash / tasdiqlash | `/start` (begona) → egaga xabar |

**Muhim:** bu V380 ning rasmiy API'si emas. Protokol ochiq manbali
[cimplesid/v380-mac](https://github.com/cimplesid/v380-mac) (MIT) dan Python'ga
ko'chirilgan va soxta kamera bilan 78 ta avtomatik testda sinalgan,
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

## Kim kirdi/chiqdi: Frigate (ixtiyoriy, ikkinchi servis)

[Frigate](https://github.com/blakeblackshear/frigate) — ochiq kodli NVR: odamni topadi (OpenVINO, GPU shart emas),
yuzni taniydi va harakat izini beradi. Kamera servisi kamera videosini Frigate'ga **qayta kodlamasdan**
ichki tarmoq orqali uzatadi (`/frigate/stream.ts`), bot esa Frigate voqealarini kuzatib xabar yuboradi:

- 🏠 **Ali uyga kirdi** / 🚶 **Ali uydan chiqdi** — rasm bilan, «🎥 Video» tugmasi bilan;
- ⚠️ **Begona odam uyga kirdi** → «👤 Bu kim?» → ism yozasiz → yuz Frigate kutubxonasiga qo'shiladi;
- 🚗 **Mashina kirdi / chiqdi** (shuningdek mototsikl, velosiped, avtobus); turgan mashina haqida xabar yo'q;
- faqat **eshikdan o'tganda** xabar keladi — ko'chada yurganlar haqida xabar yo'q. Eshik sozlanmagan
  bo'lsa, 12 soatda bir marta sozlashni eslatadi.

**`/tekshir 14:08 14:10`** — shu oraliq videosini (Frigate yozuvi, bo'lmasa SD-karta) AI bilan tekshiradi:
eshik sozlangan bo'lsa kim/nima qachon kirdi-chiqdi deb rasm bilan hisobot beradi, sozlanmagan bo'lsa —
shu videodan eshikni o'rganib, tasdiqlatadi. Eshikni o'rgatishning eng oson yo'li: kimdir eshikdan
chiqib-kirgan vaqtni `/tekshir` ga yozish.

**Boshqa kunni tekshirish.** Boshlanish va tugash vaqtlaridan keyin sanani yozing.
Masalan, `/tekshir 14:08 14:10 21.12.2026` yoki `/tekshir 14:08 14:10 kecha`.
Sana berilmasa, bot bugungi kunni oladi. Vaqt mintaqasi `TIMEZONE` orqali belgilanadi
(odatda `Asia/Tashkent`). Oraliq 15 daqiqagacha. Tugash vaqti oraliqqa kirmaydi.
Soniyalarni ham ko'rsatish mumkin, masalan `/tekshir 14:08:30 14:10:15 21.12`.
Sana oldinda keladigan eski shakl ham ishlaydi. Bu shakllar `/video` uchun ham amal qiladi.

**O'tish rasmi.** Frigate xabarida va `/tekshir` hisobotida bot izning ostonadan o'tish
vaqti bo'yicha yozuvdan kadr oladi. Mavjud bo'lsa, bir soniya oldingi va keyingi
kadrlarni ham yonma-yon ko'rsatadi. Yashil chiziq ostonani, to'q sariq doira izning
o'tish paytidagi nuqtasini bildiradi. Jonli yozuv saqlanishi uchun bir necha soniya
kutishga to'g'ri kelishi mumkin. Kerakli kadr topilmasa, bot matn va video tugmasini
yuboradi. `/tekshir` saqlangan izlarni hozirgi eshik chizig'i bilan tekshiradi va
dastlabki to'rtta o'tishning rasmini so'raydi. Bu tekshiruv uyda kim borligini o'zgartirmaydi.

**Eshik.** Kirdi/chiqdi eshik chizig'ini kesib o'tishdan aniqlanadi. `/eshik` → «🔍 SD yozuvlardan o'rganish»:
bot SD-kartadagi so'nggi «Harakat» yozuvlarini yuklab, odamlar qayerdan kirib-chiqishini topadi, rasmda
ko'rsatadi va «To'g'rimi?» deb so'raydi; keyin eshikdan o'tgan odam misolini ko'rsatib yo'nalishni tasdiqlatadi.
Topilmasa yoki noto'g'ri bo'lsa — mini app'da ikki nuqta va «uy ichkarisi» tomonini bosib o'zingiz chizasiz.
Xabardagi «↔️ Yo'nalish noto'g'ri» tugmasi ham yo'nalishni tuzatadi.

**Eshik kadr chetida bo'lsa.** Chiziqni haqiqiy ostonaga qo'ying. Strelka uy tomonini
ko'rsatishi kerak. Saqlangan chiziq o'z kuchida qoladi. Odam devor ortida ko'rinmay
qolsa yoki ostonada paydo bo'lsa, izning eshikka masofasi va harakat yo'nalishi ham
tekshiriladi. Bunday xabarda «taxmin» yoziladi. Bir izda qaytib o'tish ham sanaladi.
Yozuv uzilishi, eshik oldida to'xtab qolish yoki bir nechta odamning ustma-ust tushishi
natijaga ta'sir qilishi mumkin.

**Jonli kuzatuv.** FRIGATE_URL sozlangan va chetdagi eshik ko'rinayotgan bo'lsa, Kamera
servisi mavjud oqimni ham tekshiradi (NanoDet, taxminan 5 kadr/s). Bunda yana bir marta
kameraga ulanilmaydi, lekin dekodlash va tahlil qo'shimcha CPU ishlatadi. Frigate'ga
yuzni aniqlash uchun vaqt beriladi. Taxminan 10 s ichida mos xabar bo'lmasa, mahalliy
tahlil odamning rasmini yuboradi. Bu xabarda Frigate voqeasiga bog'liq video va
yuzni nomlash tugmalari bo'lmaydi. `DOOR_LOCAL=0` qo'shimcha tahlilni o'chiradi.
`/holat` orqali Frigate aloqasini va mahalliy tahlilga kadr kelayotganini tekshiring.

**Yozuvni tekshirish.** `/tekshir` ikkinchi linzani ajratadi va chetdagi eshik atrofini
kattalashtirib tahlil qiladi. Frigate'dagi saqlangan harakat izlari alohida taqqoslash
uchun ko'rsatiladi. Ikki natijani qo'shib sanamang. Frigate faqat harakatli bo'laklarni
saqlaganida, vaqt yozuvlar ro'yxati bilan hisoblanadi. Ro'yxat olinmasa, klip boshidan
o'tgan vaqt ko'rsatiladi. O'tish topilmasa, chiziq va izlar rasmda ko'rsatiladi.

**Kamera burilsa ham eshik unutilmaydi.** Eshik saqlanganda o'sha kadr namuna sifatida eslab qolinadi.
Har 2 daqiqada va kamera burilgandan 5 s keyin hozirgi kadr namuna bilan ko'rinish belgilari bo'yicha
solishtiriladi (ORB + RANSAC), siljish topilib eshik chizig'i ham shuncha suriladi. Ikki linzali kamerada
faqat eshik turgan linza solishtiriladi; kechki IQ rejim uchun alohida namuna o'zi qo'shiladi. Eshik
kadrdan chiqib ketsa, bot aytadi va kirdi/chiqdi xabarlari kamera qaytguncha to'xtaydi. Mini app'da
eshik **faqat 2-kamerada** (pastki linza) chiziladi: chizish rejimi uni o'zi ochadi. Kirdi/chiqdi hisobida
1-kamera e'tiborsiz — bot u yerdagi harakatni hisoblamaydi, Frigate esa u yerda harakat qidirmaydi
(`IGNORE_TOP_LENS=1`, standart; butun kadr kerak bo'lsa Frigate servisida `IGNORE_TOP_LENS=0`).

### Railway'da sozlash

1. **Kamera** servisi → Variables:
   - `FRIGATE_TOKEN` = uzun tasodifiy satr (masalan 40 ta harf-raqam) — oqim shu kalit bilan himoyalangan.
2. **New → GitHub Repo → Kamera** (ikkinchi servis), nomini **Frigate** qo'ying:
   - Settings → **Root Directory**: `/frigate` (o'zining `Dockerfile` va `railway.json` i bor);
   - Settings → **Volumes**: `/media/frigate` ga volume ulang (rasmlar, yozuvlar, yuzlar, baza; 20 GB dan);
   - Variables:
     - `FRIGATE_KAMERA_URL` = `http://${{Kamera.RAILWAY_PRIVATE_DOMAIN}}:8080/frigate/stream.ts?token=${{Kamera.FRIGATE_TOKEN}}`
     - `DETECT_WIDTH` / `DETECT_HEIGHT` — ixtiyoriy, standart `960` / `1080` (ikki linzali 1920×2160 kameraning
       yarmi). Oddiy 16:9 kamera bo'lsa: `1280` / `720`.
   - Networking → Generate Domain, port **8971** — Frigate veb-interfeysi (login `admin`, parol birinchi
     ishga tushishda Frigate logiga yoziladi).
3. **Kamera** servisi → Variables: `FRIGATE_URL` = `http://${{Frigate.RAILWAY_PRIVATE_DOMAIN}}:5000`
4. Botga `/eshik` yozing va eshikni o'rgating. Oila a'zolarini tanitish: begona xabaridagi «👤 Bu kim?»
   yoki `/yuz Ism` + yuz aniq ko'ringan 2–3 ta rasm.

Kerakli resurs: Frigate uchun ~2 GB RAM va 1–2 vCPU (Railway pulli tarif). Frigate logida
`SHM size ... too small` ogohlantirishi chiqsa — `DETECT_WIDTH/HEIGHT` ni kamaytiring.

**Diqqat — SIM trafigi:** Frigate kamerani **24/7** ko'radi. 363 kbit/s da bu sutkasiga ~4 GB,
oyiga ~120 GB 4G trafik. SIM-karta tarifi cheksiz bo'lishi kerak.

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
app/        bot (aiogram), mini app serveri (aiohttp), SD-karta xizmati, interfeys (static/index.html),
            presence*.py (Frigate: kirdi/chiqdi), door*.py (eshikni o'rganish), restream.py (Frigate oqimi)
frigate/    Frigate servisi: Dockerfile, config.template.yml, start.sh (Railway Root Directory: /frigate)
v380cam/    V380 relay protokoli: session.py (login, jonli, SD, gaplashish, PTZ), audio, dekoder, MP4
tools/      Windows diagnostika: probe, set_password
tests/      soxta V380 bulut va 78 ta avtomatik test:  python -m tests.test_all
```

## Litsenziyalar

Protokol: cimplesid/v380-mac (MIT) — `THIRD_PARTY_LICENSE_v380-mac.txt`;
avvalgi tadqiqot: j-bloggs/v380-4g-stream (MIT) — `THIRD_PARTY_LICENSE_v380-4g-stream.txt`;
odam detektori: NanoDet-Plus, OpenCV Zoo (Apache-2.0) — `app/models/NANODET_LICENSE.txt`;
shrift: Inter (SIL OFL) — `app/static/fonts/Inter-OFL.txt`; Frigate (MIT) — alohida Docker image.

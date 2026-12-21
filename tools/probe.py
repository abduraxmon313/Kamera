"""
Diagnostika: kamera bilan hammasi ishlaydimi - bosqichma-bosqich tekshiradi.

    python -m tools.probe                 # haqiqiy kamera (.env + saqlangan parol)
    python -m tools.probe --fake h264     # kamerasiz demo

Tekshiradi: dispatch -> relay -> login -> jonli video va ovoz -> SD-karta ro'yxati.
Kamerani burmaydi, chiroqni yoqmaydi, sozlamalarni o'zgartirmaydi.
Natija logs/probe_*.json ga yoziladi (parolsiz) - muammo bo'lsa shu faylni yuboring.
"""

import json
import os
import socket
import threading
import time
from datetime import datetime, timedelta

from tools._common import ROOT, base_parser, human_bytes, stamp

import cv2

from v380cam.codec import describe, detect_codec
from v380cam.config import load_config, setup_logging
from v380cam.decoder import FrameDecoder
from v380cam.session import CredentialError, dispatch


def step(n, title):
    print(f"\n[{n}] {title}")


def ok(msg):
    print(f"    OK   {msg}")


def bad(msg):
    print(f"    XATO {msg}")


def main():
    ap = base_parser("V380 ulanish diagnostikasi")
    ap.add_argument("--seconds", type=int, default=15)
    args = ap.parse_args()
    setup_logging(args.verbose)
    fake = None
    if args.fake:
        from tests.fake_v380 import FakeV380
        fake = FakeV380(codec=args.fake).start()
        cfg = fake.cam_config()
    else:
        cfg = load_config()
    report = {"time": datetime.now().isoformat(timespec="seconds"), "device_id": cfg.device_id}
    try:
        run(cfg, args.seconds, report)
    finally:
        os.makedirs(os.path.join(ROOT, "logs"), exist_ok=True)
        path = os.path.join(ROOT, "logs", f"probe_{stamp()}.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, ensure_ascii=False)
        print(f"\nHisobot: {path}")
        if fake:
            fake.stop()


def run(cfg, seconds, report):
    step(1, "Sozlamalar")
    ok(f"kamera ID={cfg.device_id}  foydalanuvchi={cfg.username}  parol={'*' * 8}")

    step(2, "V380 dispatch: kamera qaysi relay serverga ulangan")
    if cfg.relay:
        ok(f"qo'lda berilgan relay: {cfg.relay}")
    else:
        try:
            relays = dispatch(cfg.device_id)
            ok(", ".join(relays))
            report["relays"] = relays
        except Exception as e:
            bad(f"{e}\n         -> internet yoki dispa1.av380.net bloklangan bo'lishi mumkin")
            report["dispatch_error"] = str(e)
            return

    step(3, "Login (kamera ID + kamera paroli)")
    t = time.monotonic()
    try:
        sess = cfg.session().connect()
    except CredentialError as e:
        bad(f"{e}\n         -> V380 Pro > DOM > Settings > Password dagi parolni tekshiring")
        report["login"] = str(e)
        return
    except Exception as e:
        bad(f"{type(e).__name__}: {e}\n         -> kamera onlaynmi? V380 Pro ilovasida ko'rinyaptimi?")
        report["login"] = str(e)
        return
    report["login_s"] = round(time.monotonic() - t, 2)
    report["relay"] = sess.relay
    report["device"] = sess.info
    ok(f"{report['login_s']} s, relay {sess.relay}, qurilma: {sess.info}")

    step(4, f"Jonli video va ovoz ({seconds} s)")
    t_open = time.monotonic()
    try:
        sock = sess.start_live()
    except Exception as e:
        bad(f"{type(e).__name__}: {e}")
        report["live"] = str(e)
        return
    st = {"bytes": 0, "frames": 0, "keys": 0, "audio": 0, "audio_codec": None, "first_key": None,
          "codec": None, "img": None}
    dec = FrameDecoder()

    def on(f):
        st["bytes"] += len(f.data)
        if f.kind == "audio":
            st["audio"] += 1
            st["audio_codec"] = f.codec
            return
        st["frames"] += 1
        if f.is_key:
            st["keys"] += 1
            if st["first_key"] is None:
                st["first_key"] = round(time.monotonic() - t_open, 2)
                st["codec"] = detect_codec(f.data)
        if st["img"] is None:
            out = dec.decode(f)
            if out:
                st["img"] = out[-1]

    err = []

    def reader():
        try:
            sess.read_live(sock, on, lambda: time.monotonic() - t_open > seconds)
        except (OSError, socket.timeout) as e:
            err.append(e)

    th = threading.Thread(target=reader, daemon=True)
    th.start()
    th.join(seconds + 20)
    sock.close()
    dur = time.monotonic() - t_open
    if not st["frames"]:
        bad(f"video kelmadi {err[:1]}. Kamera 4G orqali onlaynmi?")
        report["live"] = "no_frames"
        return
    kbps = st["bytes"] * 8 / dur / 1000
    img = st["img"]
    report["live"] = {k: v for k, v in st.items() if k != "img"}
    report["live"].update(fps=round(st["frames"] / dur, 1), kbps=round(kbps),
                          mb_per_hour=round(kbps / 8 * 3.6 / 1.024, 1),
                          resolution=f"{img.shape[1]}x{img.shape[0]}" if img is not None else None)
    L = report["live"]
    ok(f"codec: {describe(st['codec'])}, o'lcham {L['resolution']}, {L['fps']} fps")
    ok(f"birinchi kalit kadr: {st['first_key']} s")
    ok(f"ovoz: {st['audio']} kadr ({st['audio_codec'] or 'yo`q'})")
    ok(f"trafik: {human_bytes(st['bytes'])} -> {kbps:.0f} kbit/s ~ {L['mb_per_hour']} MB/soat")
    if img is not None:
        os.makedirs(os.path.join(ROOT, "snapshots"), exist_ok=True)
        p = os.path.join(ROOT, "snapshots", f"probe_{stamp()}.jpg")
        cv2.imwrite(p, img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        ok(f"kadr saqlandi: {p}")

    step(5, "SD-karta yozuvlari (bugun va kecha)")
    report["sd"] = {}
    for d in (datetime.now(), datetime.now() - timedelta(days=1)):
        try:
            recs = sess.list_recordings(d.year, d.month, d.day)
            total = sum(r.end - r.start for r in recs)
            ok(f"{d:%Y-%m-%d}: {len(recs)} ta yozuv, jami {total // 60} daqiqa")
            report["sd"][f"{d:%Y-%m-%d}"] = len(recs)
        except Exception as e:
            bad(f"{d:%Y-%m-%d}: {e}")
            report["sd"][f"{d:%Y-%m-%d}"] = str(e)
    print("\nHammasi OK bo'lsa - Railway'ga joylashingiz mumkin.")


if __name__ == "__main__":
    main()

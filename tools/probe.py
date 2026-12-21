"""
1-QADAM: Diagnostika. Kameraga ulanish mumkinmi va oqim qanday - bosqichma-bosqich.

    python -m tools.probe                 # 20 soniya oqimni tahlil qiladi
    python -m tools.probe --seconds 60
    python -m tools.probe --fake h264     # kamerasiz demo

Kamera sozlamalariga HECH NIMA yozmaydi - faqat ko'rish (live view) so'rovi yuboradi,
xuddi V380 Pro ilovasi kabi. Natija logs/probe_*.json ga yoziladi (parolsiz).
"""

import json
import os
import socket
import time
from datetime import datetime

from tools._common import ROOT, base_parser, human_bytes, stamp

from v380cam.cloud import KEEPALIVE, AuthError, V380Cloud
from v380cam.codec import describe, detect_codec
from v380cam.config import load_config, setup_logging
from v380cam.decoder import FrameDecoder
from v380cam.protocol import PacketParser

import cv2


def step(n, title):
    print(f"\n[{n}] {title}")


def ok(msg):
    print(f"    OK   {msg}")


def bad(msg):
    print(f"    XATO {msg}")


def main():
    ap = base_parser("V380 ulanish diagnostikasi")
    ap.add_argument("--seconds", type=int, default=20)
    args = ap.parse_args()
    setup_logging(args.verbose)
    fake = None
    if args.fake:
        from tests.fake_v380 import FakeV380
        fake = FakeV380(codec=args.fake).start()
        cfg = fake.cloud_config()
    else:
        cfg = load_config()
    report = {"time": datetime.now().isoformat(timespec="seconds"),
              "device_id": cfg.device_id, "server": cfg.server}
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
    cloud = V380Cloud(cfg)
    step(1, "Sozlamalar")
    ok(f"device_id={cfg.device_id}  server={cfg.server}  parol={'*' * 8}")

    step(2, f"DNS: {cloud.domain} (faqat ma'lumot uchun)")
    try:
        ips = sorted({a[4][0] for a in socket.getaddrinfo(cloud.domain, None)})
        ok(", ".join(ips))
        report["dns"] = ips
    except OSError as e:
        print(f"    --   aniqlanmadi ({e}); bu odatiy bo'lishi mumkin")

    step(3, "Bulut serveri portlari (TCP)")
    reach = {}
    for name, port in (("register", cfg.register_port), ("api", cfg.api_port),
                       ("stream", cfg.stream_port)):
        t = time.monotonic()
        try:
            socket.create_connection((cfg.server, port), timeout=8).close()
            ms = (time.monotonic() - t) * 1000
            ok(f"{name:8} {cfg.server}:{port}  {ms:.0f} ms")
            reach[name] = round(ms)
        except OSError as e:
            bad(f"{name:8} {cfg.server}:{port}  {e}")
            reach[name] = None
    report["tcp_ms"] = reach
    if reach.get("api") is None:
        bad("API serverga ulanib bo'lmadi. Internet/firewall yoki server IP noto'g'ri "
            "(README: 'Serverni aniqlash').")
        return

    step(4, "Register (4G kamerani tayyorlash)")
    try:
        report["register"] = cloud.register()
        (ok if report["register"] else bad)(f"natija={report['register']} (False bo'lsa ham davom etamiz)")
    except OSError as e:
        bad(str(e))

    step(5, "Login")
    t = time.monotonic()
    try:
        sess = cloud.login()
    except AuthError as e:
        bad(f"{e}\n         -> Qurilma parolini tekshiring: python -m tools.set_password")
        report["login"] = "auth_error"
        return
    except Exception as e:
        bad(f"{type(e).__name__}: {e}")
        report["login"] = str(e)
        return
    report["login_s"] = round(time.monotonic() - t, 3)
    report["device_info"] = sess.info
    ok(f"{report['login_s']} s, qurilma ma'lumoti: {sess.info}")

    step(6, f"Video oqim ({seconds} s)")
    t_open = time.monotonic()
    try:
        sock = cloud.open_stream(sess)
    except Exception as e:
        bad(f"{type(e).__name__}: {e}")
        report["stream"] = str(e)
        return
    sock.settimeout(2)
    parser, dec = PacketParser(sess.cipher), FrameDecoder()
    nbytes = frames = keys = 0
    first_frame = first_key = None
    key_idx, metas, lat = [], [], []
    img, codec = None, None
    last_ka = time.monotonic()
    while time.monotonic() - t_open < seconds:
        try:
            data = sock.recv(65536)
            if not data:
                bad("server oqimni yopdi")
                break
        except socket.timeout:
            data = b""
        if time.monotonic() - last_ka > 5:
            sock.sendall(KEEPALIVE)
            last_ka = time.monotonic()
        nbytes += len(data)
        for f in parser.feed(data):
            now = time.monotonic()
            first_frame = first_frame or now - t_open
            if len(metas) < 5:
                metas.append(f.meta.hex())
            ts = int.from_bytes(f.meta[:8], "little")
            if abs(ts / 1000 - time.time()) < 86400:      # metada ms-vaqtga o'xshasa
                lat.append(time.time() * 1000 - ts)
            if f.is_key:
                keys += 1
                key_idx.append(frames)
                if first_key is None:
                    first_key = now - t_open
                    codec = detect_codec(f.data)
            frames += 1
            if img is None:
                out = dec.decode(f)
                if out:
                    img = out[-1]
    sock.close()
    dur = time.monotonic() - t_open
    if not frames:
        bad("birorta ham video kadr kelmadi. 4G kamera onlaynmi? V380 Pro ilovasida tekshiring.")
        report["stream"] = "no_frames"
        return
    gop = (key_idx[-1] - key_idx[0]) / (len(key_idx) - 1) if len(key_idx) > 1 else None
    kbps = nbytes * 8 / dur / 1000
    report["stream"] = {
        "codec": codec, "frames": frames, "key_frames": keys,
        "fps": round(frames / dur, 2), "gop_frames": gop,
        "first_frame_s": round(first_frame, 3), "first_key_s": round(first_key, 3) if first_key else None,
        "bitrate_kbps": round(kbps, 1),
        "traffic_MB_per_hour": round(kbps / 8 * 3600 / 1024, 1),
        "traffic_GB_per_day_247": round(kbps / 8 * 86400 / 1024 / 1024, 2),
        "resolution": f"{img.shape[1]}x{img.shape[0]}" if img is not None else None,
        "dropped_frames": parser.dropped_frames, "resync_bytes": parser.resync_bytes,
        "decode_errors": dec.errors, "meta_samples": metas,
        "meta_latency_ms_median": sorted(lat)[len(lat) // 2] if lat else None,
    }
    s = report["stream"]
    ok(f"codec: {describe(codec)}   o'lcham: {s['resolution']}")
    ok(f"{frames} kadr / {dur:.1f} s = {s['fps']} fps, kalit kadr har {gop} kadrda")
    ok(f"birinchi kadr {s['first_frame_s']} s, birinchi kalit kadr {s['first_key_s']} s")
    ok(f"trafik: {human_bytes(nbytes)} -> {kbps:.0f} kbit/s = "
       f"{s['traffic_MB_per_hour']} MB/soat = {s['traffic_GB_per_day_247']} GB/kun (24/7)")
    if lat:
        ok(f"metadata vaqt belgisi bo'yicha kechikish ~{s['meta_latency_ms_median']:.0f} ms (taxminiy)")
    print(f"    meta namunalar: {metas[:2]}")
    if codec == "h264":
        ok("Kamerangiz H.264 yuboradi - bu loyiha uni qo'llaydi (upstream muxer/RTSP qo'llamaydi).")
    if img is not None:
        os.makedirs(os.path.join(ROOT, "snapshots"), exist_ok=True)
        p = os.path.join(ROOT, "snapshots", f"probe_{stamp()}.jpg")
        cv2.imwrite(p, img, [cv2.IMWRITE_JPEG_QUALITY, 92])
        ok(f"birinchi kadr saqlandi: {p}")
        report["snapshot"] = p
    else:
        bad("kadrlar keldi, lekin dekodlanmadi - logs/ dagi hisobotni yuboring")


if __name__ == "__main__":
    main()

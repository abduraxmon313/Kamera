"""Kamerasiz: python -m unittest tests.test_door"""

import asyncio
import tempfile
import time
import unittest
from datetime import date
from fractions import Fraction
from unittest.mock import AsyncMock, Mock, patch

import av
import cv2
import numpy as np

from app.door_bot import DoorBot, parse_range, range_epoch, recording_time
from app.doorgeo import edge_side, passages
from app.doorlearn import Track, Tracker, detect_lens, example_strip
from app.doorlive import LiveDoor
from app.presence import Frigate, PresenceWatcher, event_passages


def point(x, y):
    return x / 520, 0.5 + y / 584


DOOR = {"line": [point(452, 188), point(502, 88)], "region": [0, 0.5, 1, 0.5],
        "aspect": 8 / 9, "inside": 1}
APPROACH = [point(x, 135) for x in (370, 395, 428, 456, 468)]


def event(pts, now, ended=True):
    return {"id": "x", "label": "person", "end_time": now if ended else None,
            "data": {"path_data": [[p, now - 5 + i * .2] for i, p in enumerate(pts)]}}


class Geometry(unittest.TestCase):
    def test_edge(self):
        self.assertEqual(edge_side(DOOR), 1)
        self.assertEqual(passages(DOOR, APPROACH), [("in", 4, True)])
        self.assertEqual(passages(DOOR, APPROACH[::-1]), [("out", 0, True)])
        self.assertEqual(passages(dict(DOOR, inside=-1), APPROACH), [("out", 4, True)])
        self.assertFalse(passages(DOOR, APPROACH, ended=False))
        self.assertFalse(passages(DOOR, APPROACH, label="car"))

    def test_non_crossings(self):
        for pts in (APPROACH + APPROACH[::-1], APPROACH[:3],
                    [point(477, 135), point(479, 135), point(475, 135)],
                    [point(470 - i, 70 + i * 2) for i in range(55)],
                    [point(x, 247) for x in (350, 395, 426, 499)],
                    [(x, y - .5) for x, y in APPROACH]):
            self.assertFalse(passages(DOOR, pts), pts)
        self.assertFalse(passages(dict(DOOR, line=[point(260, 40), point(260, 200)]),
                                  [point(x, 120) for x in (100, 160, 250)]))

    def test_short_occlusion_requires_box_at_edge(self):
        pts = [point(x, y) for x, y in [(465, 155), (470, 144), (477, 140), (485, 138)]]
        boxes = [(x - .04, y - .14, x + .04, y) for x, y in pts]
        self.assertFalse(passages(DOOR, pts))
        self.assertEqual(passages(DOOR, pts, boxes=boxes), [("in", 3, True)])

    def test_sparse_track_must_move_consistently(self):
        pts = [point(x, y) for x, y in [(467, 151), (473, 146), (480, 140)]]
        boxes = [(x - .04, y - .14, x + .04, y) for x, y in pts]
        self.assertEqual(passages(DOOR, pts, boxes=boxes, times=[0, .33, .67]), [("in", 2, True)])
        self.assertFalse(passages(DOOR, pts, boxes=boxes, times=[0, .1, .2]))
        pts[1] = point(465, 146)
        self.assertFalse(passages(DOOR, pts, boxes=boxes, times=[0, .33, .67]))

    def test_two_crossings_inside_segment(self):
        pts = [point(x, 140) for x in (421, 470, 498, 500, 455)]
        self.assertEqual(passages(DOOR, pts), [("in", 2, False), ("out", 4, False)])

    def test_bad_sample_and_thumbnail_are_not_last_position(self):
        ev = event(APPROACH, time.time())
        ev["data"]["path_data"].insert(1, [None, 0])
        ev["data"]["box"] = [0.55, 0.6, 0.2, 0.12]
        self.assertEqual([k for k, *_ in event_passages(ev, DOOR)], ["in"])

    def test_lens_and_roi_mapped_back(self):
        frame = np.zeros((216, 192, 3), np.uint8)
        frame[108:, 84:] = 255
        det = Mock()
        det.detect.return_value = [(0, 0, 1, 1, .5, "person")]
        result = detect_lens(frame, det, DOOR)
        crop = det.detect.call_args.args[0]
        self.assertEqual(crop.shape[:2], (108, 108))
        self.assertEqual(crop.min(), 255)
        self.assertEqual(result[0][:4], (84 / 192, .5, 1, 1))

    def test_missed_detection_and_gap(self):
        tracker = Tracker()
        d = (.5, .55, .6, .8, .8, "person")
        tracker.update(0, [d])
        tracker.update(.2, [])
        tracker.update(.4, [d])
        done = tracker.update(2, [d])
        self.assertEqual(len(done[0].pts), 2)
        self.assertEqual(len(tracker.active[0].pts), 1)

    def test_recording_gaps(self):
        segments = [dict(start_time=91, end_time=110), dict(start_time=140, end_time=155)]
        self.assertEqual(recording_time(100, 9, segments), 109)
        self.assertEqual(recording_time(100, 12, segments), 142)
        self.assertEqual(recording_time(100, 12, []), 112)


class Playback(unittest.TestCase):
    def test_range(self):
        today = date(2026, 12, 22)
        expected = (date(2026, 12, 21), (22, 9, 0), (22, 11, 0))
        for arg in ("21.12", "21.12.26", "21.12.2026", "2026-12-21", "kecha"):
            self.assertEqual(parse_range("22:09 22:11 " + arg, today), expected)
            self.assertEqual(parse_range(arg + " 22:09 22:11", today), expected)
        self.assertEqual(parse_range("22:09:45 22:10:15", today), (today, (22, 9, 45), (22, 10, 15)))
        self.assertEqual(parse_range("22:09 22:11 kecha", date(2027, 1, 1))[0], date(2026, 12, 31))
        for bad in ("22:09 22:11 31.11", "22:09 24:01 21.12", "22:09 22:11 21.12 abc"):
            with self.assertRaises(ValueError):
                parse_range(bad, today)

    def test_variable_frame_rate_photos_align_with_track(self):
        with tempfile.NamedTemporaryFile(suffix=".mp4") as path:
            with av.open(path.name, "w") as cap:
                stream = cap.add_stream("mpeg4", rate=25)
                stream.codec_context.width, stream.codec_context.height = 192, 216
                for i, pts in enumerate((50, 52, 53, 90, 110)):
                    frame = av.VideoFrame.from_ndarray(np.full((216, 192, 3), 50 * i, np.uint8), format="bgr24")
                    frame.pts, frame.time_base = pts, Fraction(1, 25)
                    cap.mux(stream.encode(frame))
                cap.mux(stream.encode())
            tr = Track(clip=path.name)
            for pts in (52, 53, 110):
                tr.add((pts - 50) / 25, (.8, .55, .95, .74))
            strip = cv2.imdecode(np.frombuffer(example_strip(tr, DOOR, 1), np.uint8), cv2.IMREAD_COLOR)
            np.testing.assert_allclose(strip[300, [100, 580, 1060], 0], [50, 100, 200], atol=8)


class RecordingPhoto(unittest.IsolatedAsyncioTestCase):
    async def test_crossing_frames_use_path_time_and_lower_lens(self):
        f = Frigate("http://frigate")
        ts = 12345.25
        ev = dict(event(APPROACH[::-1], ts + 5), camera="door")
        ev["data"]["box"] = [.1, .2, .4, .2]
        images = {}
        for dt, color in [(-1, 50), (0, 100), (1, 200)]:
            frame = np.zeros((216, 192, 3), np.uint8)
            frame[108:, 84:] = color
            images[f"/door/recordings/{ts + dt}/snapshot.jpg"] = cv2.imencode(".jpg", frame)[1].tobytes()
        f._bytes = AsyncMock(side_effect=lambda path, **kw: images[path])
        photo = await f.crossing_photo(ev, DOOR, ts)
        strip = cv2.imdecode(np.frombuffer(photo, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(strip.shape, (480, 1440, 3))
        np.testing.assert_allclose(strip[300, [100, 580, 1060], 0], [50, 100, 200], atol=5)
        self.assertEqual(f._bytes.await_count, 3)

    async def test_live_waits_for_segment_and_missing_neighbors_are_optional(self):
        f = Frigate("http://frigate")
        ts = time.time()
        ev = event(APPROACH[::-1], ts + 5)
        frame = cv2.imencode(".jpg", np.zeros((216, 192, 3), np.uint8))[1].tobytes()
        f.recording_frame = AsyncMock(side_effect=[None, frame, None, None])
        with patch("app.presence.asyncio.sleep", new_callable=AsyncMock) as sleep:
            photo = await f.crossing_photo(ev, DOOR, ts, live=True)
            sleep.assert_awaited_once()
        self.assertEqual(cv2.imdecode(np.frombuffer(photo, np.uint8), 1).shape, (480, 480, 3))
        self.assertEqual([a.args[1] for a in f.recording_frame.await_args_list[:2]], [ts, ts])

    async def test_missing_recording_does_not_reuse_event_snapshot(self):
        f = Frigate("http://frigate")
        f._bytes = AsyncMock(return_value=None)
        send = AsyncMock()
        w = PresenceWatcher(f, {"door": DOOR}, send)
        await w._handle(event(APPROACH, time.time() - 60), time.time())
        await asyncio.gather(*w._deliveries)
        send.assert_awaited_once()
        self.assertIsNone(send.await_args.args[-1])
        self.assertIn("/kamera/recordings/", f._bytes.await_args.args[0])
        f._bytes.assert_awaited_once()

    async def test_tekshir_includes_earlier_event_only_at_crossing(self):
        bot, f = AsyncMock(), AsyncMock()
        check = DoorBot(bot, {"door": DOOR}, None, Mock(), f)
        d, a, b = parse_range("22:09 22:11 21.12.2026", date(2026, 12, 22))
        start, end = range_epoch(d, a), range_epoch(d, b)
        ev = dict(event(APPROACH, start + 65), start_time=start - 100)
        f.events.return_value = [ev, event(APPROACH[::-1], end + 5), event(APPROACH, start - 5)]
        f.crossing_photo.return_value = b"ostona"
        f.segments.return_value = []
        check._fetch_range = AsyncMock(return_value=([("clip", start - 3, False)], "Frigate yozuvi"))
        check._analyze = AsyncMock()
        await check.check(1, d, a, b)
        self.assertLess(f.events.await_args.args[0], ev["start_time"])
        f.crossing_photo.assert_awaited_once_with(ev, DOOR, ev["data"]["path_data"][-1][1])
        bot.send_photo.assert_awaited_once()
        self.assertEqual(bot.send_photo.await_args.args[1].data, b"ostona")
        self.assertIn("22:10:00", bot.send_photo.await_args.kwargs["caption"])
        self.assertIn("KIRDI", bot.send_photo.await_args.kwargs["caption"])
        self.assertNotIn("CHIQDI", bot.send_message.return_value.edit_text.await_args.args[0])


class Monitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = time.time()
        self.send = AsyncMock()
        self.w = PresenceWatcher(AsyncMock(), {"door": DOOR}, self.send)
        self.w.f.crossing_photo.return_value = b"ostona"
        self.local = LiveDoor(None, self.w)

    async def test_event_updates(self):
        ev = event(APPROACH, self.now, ended=False)
        await self.w._handle(ev, self.now)
        self.send.assert_not_awaited()
        ev["end_time"] = self.now
        await self.w._handle(ev, self.now)
        await self.w._handle(ev, self.now)
        await asyncio.gather(*self.w._deliveries)
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[3], b"ostona")
        self.w.f.snapshot.assert_not_called()
        self.assertEqual(self.w.f.crossing_photo.call_args.args[2], ev["data"]["path_data"][-1][1])

    async def test_return_in_same_event(self):
        pts = [point(x, 140) for x in (420, 499, 450)]
        await self.w._handle(event(pts, self.now), self.now)
        await asyncio.gather(*self.w._deliveries)
        self.assertEqual([c.args[0] for c in self.send.await_args_list], ["in", "out"])
        self.assertEqual(len({c.args[2] for c in self.w.f.crossing_photo.await_args_list}), 2)

    async def test_no_duplicate_across_sources(self):
        await self.w._handle(event(APPROACH, self.now), self.now)
        self.local.pending = [("in", self.now - 5, True, b"jpg")]
        await self.local.flush(self.now + 10)
        await asyncio.gather(*self.w._deliveries)
        self.send.assert_awaited_once()

    async def test_local_return_uses_each_crossing_frame(self):
        tr = Track()
        for i, x in enumerate((420, 499, 450)):
            px, py = point(x, 140)
            tr.add(i, (px - .02, py - .15, px + .02, py))
        self.local.photos = {0: b"start", 1: b"first", 2: b"second"}
        self.local.collect(tr, DOOR, ended=True)
        self.assertEqual([item[-1] for item in self.local.pending], [b"first", b"second"])

    async def test_live_without_frigate_event(self):
        raw = av.VideoFrame.from_ndarray(np.zeros((216, 192, 3), np.uint8), format="bgr24")
        det = self.local.detector = Mock()
        for i, (x, y) in enumerate(APPROACH):
            u = (x - 84 / 192) / (108 / 192)
            det.detect.return_value = [(u - .12, .12, u + .12, (y - .5) * 2, .8, "person")]
            self.local.analyze(self.now + i * .2, raw, DOOR)
        det.detect.return_value = []
        self.local.analyze(self.now + 3, raw, DOOR)
        await self.local.flush(self.now + 4)
        self.send.assert_not_awaited()
        await self.local.flush(self.now + 12)
        self.send.assert_awaited_once()
        self.assertEqual(self.send.await_args.args[0], "in")


if __name__ == "__main__":
    unittest.main()

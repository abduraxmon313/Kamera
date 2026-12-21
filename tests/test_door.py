"""Kamerasiz: python -m unittest tests.test_door"""

import time
import unittest
from unittest.mock import AsyncMock, Mock

import av
import numpy as np

from app.door_bot import recording_time
from app.doorgeo import edge_side, passages
from app.doorlearn import Tracker, detect_lens
from app.doorlive import LiveDoor
from app.presence import PresenceWatcher, event_passages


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


class Monitor(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = time.time()
        self.send = AsyncMock()
        self.w = PresenceWatcher(AsyncMock(), {"door": DOOR}, self.send)
        self.local = LiveDoor(None, self.w)

    async def test_event_updates(self):
        ev = event(APPROACH, self.now, ended=False)
        await self.w._handle(ev, self.now)
        self.send.assert_not_awaited()
        ev["end_time"] = self.now
        await self.w._handle(ev, self.now)
        await self.w._handle(ev, self.now)
        self.send.assert_awaited_once()

    async def test_return_in_same_event(self):
        pts = [point(x, 140) for x in (420, 499, 450)]
        await self.w._handle(event(pts, self.now), self.now)
        self.assertEqual([c.args[0] for c in self.send.await_args_list], ["in", "out"])

    async def test_no_duplicate_across_sources(self):
        await self.w._handle(event(APPROACH, self.now), self.now)
        self.local.pending = [("in", self.now - 5, True, b"jpg")]
        await self.local.flush(self.now + 10)
        self.send.assert_awaited_once()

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

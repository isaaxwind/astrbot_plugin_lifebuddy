from __future__ import annotations

import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import astrbot.api  # noqa: F401
except ImportError:
    for name in ("astrbot", "astrbot.api", "astrbot.api.event"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["astrbot.api"].logger = logging.getLogger("bm-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object

from lifebuddy.bm_cmd import (
    average_level,
    format_level_pair,
    format_recommend,
    handle_bm,
    new_to_old_level,
    parse_bm_args,
    pick_neighbors,
)
from lifebuddy.chart_stats import ChartStatRow, CollectMeta, DIFF_SP, level_as_float
from lifebuddy.store import BuddyStore


class Event:
    def __init__(self, message: str = "/bm"):
        self.message_str = message
        self.sent: list[str] = []

    def plain_result(self, text):
        return text

    async def send(self, text):
        self.sent.append(text)


class ParseBmArgsTests(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(parse_bm_args(["b", "300", "120"]), (0, 300, 120.0, None))
        self.assertEqual(parse_bm_args(["s", "800", "90.5"]), (DIFF_SP, 800, 90.5, None))
        self.assertEqual(parse_bm_args(["绿", "200", "100"])[0], 0)

    def test_bad(self):
        self.assertIsNotNone(parse_bm_args([])[3])
        self.assertIsNotNone(parse_bm_args(["x", "1", "1"])[3])
        self.assertIsNotNone(parse_bm_args(["b", "1", "120"])[3])


class NeighborTests(unittest.TestCase):
    def _rows(self):
        return [
            ChartStatRow(1, "近", "A", 0, 8, "8", 295, 118000),
            ChartStatRow(2, "远", "B", 0, 14, "14", 900, 200000),
            ChartStatRow(3, "也近", "C", 0, 9, "9.2", 310, 122000),
            ChartStatRow(4, "中", "D", 0, 10, "10", 400, 150000),
        ]

    def test_picks_closest(self):
        picked = pick_neighbors(self._rows(), target_notes=300, target_ms=120000, limit=2)
        names = [row.name for _d, row in picked]
        self.assertEqual(names, ["近", "也近"])

    def test_average_and_format(self):
        picked = pick_neighbors(self._rows(), target_notes=300, target_ms=120000, limit=2)
        self.assertAlmostEqual(average_level(picked), (8 + 9.2) / 2, places=3)
        self.assertEqual(level_as_float(9, "9.2"), 9.2)
        text = format_recommend(0, 300, 120, picked, CollectMeta(10, 4, 0, 0, 4))
        self.assertIn("绿谱定级参考", text)
        # 8.6 -> round 9（新）7（旧）
        self.assertIn("推荐等级：9（新）7（旧）", text)
        self.assertIn("近", text)
        self.assertNotIn("远", text)

    def test_new_to_old_level(self):
        self.assertEqual(new_to_old_level(1), 1)
        self.assertEqual(new_to_old_level(2), 1)
        self.assertEqual(new_to_old_level(6), 4)
        self.assertEqual(new_to_old_level(12), 10)
        self.assertEqual(new_to_old_level(13), 11)
        self.assertEqual(new_to_old_level(14), 11)
        self.assertEqual(new_to_old_level(15), 12)
        self.assertEqual(new_to_old_level(18), 15)
        self.assertEqual(format_level_pair(6), "6（新）4（旧）")
        self.assertEqual(format_level_pair(8.6), "9（新）7（旧）")


class HandleBmTests(unittest.IsolatedAsyncioTestCase):
    async def test_recommend_from_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "bm.db")
            store.upsert_chart_note_stats(1, {0: (295, 118000)})
            store.upsert_chart_note_stats(2, {0: (310, 122000)})
            store.upsert_chart_note_stats(3, {0: (900, 200000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [
                        {"id": 1, "name": "近", "Charter": "A", "level": [8, 10, 12], "levelLabels": ["8", "", ""]},
                        {"id": 2, "name": "也近", "Charter": "B", "level": [9, 11, 13], "levelLabels": ["9.2", "", ""]},
                        {"id": 3, "name": "远", "Charter": "C", "level": [14, 15, 16], "levelLabels": ["14", "", ""]},
                    ]

            event = Event("/bm b 300 120")
            texts = [item async for item in handle_bm(event, store, FakeRbdx(), ["b", "300", "120"])]
            self.assertEqual(texts, [])
            result = event.sent[-1]
            self.assertIn("推荐等级", result)
            self.assertIn("近", result)
            self.assertIn("也近", result)
            store.close()


if __name__ == "__main__":
    unittest.main()

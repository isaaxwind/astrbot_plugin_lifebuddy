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
    average_scores,
    format_level_pair,
    format_new_level,
    format_old_level,
    format_recommend,
    handle_bm,
    old_label_from_new_label,
    parse_bm_args,
    parse_level_tier,
    pick_neighbors,
    to_new_score,
    to_old_score,
)
from lifebuddy.chart_stats import ChartStatRow, CollectMeta, DIFF_SP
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


class TierScoreTests(unittest.TestCase):
    def test_parse_tiers(self):
        self.assertEqual(parse_level_tier(8, "8"), (8, 1))
        self.assertEqual(parse_level_tier(12, "12"), (12, 1))
        self.assertEqual(parse_level_tier(12, "12.10"), (12, 10))
        self.assertEqual(parse_level_tier(13, "13.7"), (13, 7))
        self.assertEqual(parse_level_tier(14, "14.0"), (14, 1))
        self.assertEqual(parse_level_tier(14, "14.6"), (14, 7))
        self.assertEqual(parse_level_tier(16, "16.3"), (16, 3))

    def test_old_score_mid_of_11(self):
        # Old 11 has 14 tiers; 13.8 and 14.0 share 11.8; 14.1 is 11.9.
        a = to_old_score(13, "13.7")
        b = to_old_score(13, "13.8")
        c = to_old_score(14, "14.0")
        d = to_old_score(14, "14.1")
        self.assertAlmostEqual(a, 11.0 + 6 / 14.0, places=5)
        self.assertAlmostEqual(b, 11.0 + 7 / 14.0, places=5)
        self.assertAlmostEqual(c, b, places=5)
        self.assertAlmostEqual(d, 11.0 + 8 / 14.0, places=5)
        self.assertEqual(format_old_level(b), "11.8")
        self.assertEqual(format_old_level(c), "11.8")
        self.assertEqual(format_old_level(d), "11.9")
        self.assertAlmostEqual((a + b) / 2, 11.0 + 6.5 / 14.0, places=5)

    def test_new_score_uses_tiers_not_float(self):
        self.assertAlmostEqual(to_new_score(12, "12.10"), 12.9, places=5)
        self.assertAlmostEqual(to_new_score(13, "13.1"), 13.0, places=5)
        self.assertEqual(to_new_score(9, "9"), 9.0)


class NeighborTests(unittest.TestCase):
    def _rows(self):
        return [
            ChartStatRow(1, "近", "A", 0, 8, "8", 295, 118000),
            ChartStatRow(2, "远", "B", 0, 14, "14.3", 900, 200000),
            ChartStatRow(3, "也近", "C", 0, 9, "9", 310, 122000),
            ChartStatRow(4, "中", "D", 0, 10, "10", 400, 150000),
        ]

    def test_picks_closest(self):
        picked = pick_neighbors(self._rows(), target_notes=300, target_ms=120000, limit=2)
        names = [row.name for _d, row in picked]
        self.assertEqual(names, ["近", "也近"])

    def test_average_and_format(self):
        picked = pick_neighbors(self._rows(), target_notes=300, target_ms=120000, limit=2)
        scores = average_scores(picked)
        assert scores is not None
        avg_new, avg_old = scores
        self.assertAlmostEqual(avg_new, 8.5, places=3)
        self.assertAlmostEqual(avg_old, 6.5, places=3)
        text = format_recommend(0, 300, 120, picked, CollectMeta(10, 4, 0, 0, 4))
        self.assertIn("绿谱定级参考", text)
        self.assertIn("推荐等级：8.5（新）6.5（旧）", text)
        self.assertIn("近", text)
        self.assertNotIn("远", text)

    def test_high_tier_average_format(self):
        rows = [
            ChartStatRow(1, "a", "A", 2, 13, "13.7", 500, 120000),
            ChartStatRow(2, "b", "B", 2, 13, "13.8", 510, 121000),
        ]
        scored = [(0.0, rows[0]), (0.0, rows[1])]
        scores = average_scores(scored)
        assert scores is not None
        avg_new, avg_old = scores
        self.assertAlmostEqual(avg_old, 11.0 + 6.5 / 14.0, places=5)
        self.assertEqual(format_old_level(avg_old), "11.8")
        self.assertEqual(format_new_level(to_new_score(12, "12.10")), "12.10")
        self.assertEqual(format_old_level(10.0 + 9 / 10.0), "10.10")
        self.assertEqual(format_old_level(13.0 + 1 / 3.0), "13.2")
        self.assertEqual(
            format_level_pair(avg_new, avg_old),
            f"{format_new_level(avg_new)}（新）11.8（旧）",
        )

    def test_pair_tiers_match_except_13_14(self):
        # 12.5 continuous mid is 12.4; old must still display 10.5, not 10.4.
        mid_12 = to_new_score(12, "12.5")
        self.assertEqual(format_new_level(mid_12), "12.5")
        self.assertEqual(format_level_pair(mid_12, 10.4), "12.5（新）10.5（旧）")
        self.assertEqual(old_label_from_new_label("12.5"), "10.5")
        self.assertEqual(old_label_from_new_label("12.10"), "10.10")
        self.assertEqual(old_label_from_new_label("15.3"), "12.3")
        self.assertEqual(old_label_from_new_label("16.2"), "13.2")
        self.assertEqual(old_label_from_new_label("13.8"), "11.8")
        self.assertEqual(old_label_from_new_label("14.0"), "11.8")
        self.assertEqual(old_label_from_new_label("14.1"), "11.9")
        self.assertEqual(old_label_from_new_label("8.5"), "6.5")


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
                        {"id": 2, "name": "也近", "Charter": "B", "level": [9, 11, 13], "levelLabels": ["9", "", ""]},
                        {"id": 3, "name": "远", "Charter": "C", "level": [14, 15, 16], "levelLabels": ["14", "", ""]},
                    ]

            event = Event("/bm b 300 120")
            texts = [item async for item in handle_bm(event, store, FakeRbdx(), ["b", "300", "120"])]
            self.assertEqual(texts, [])
            result = event.sent[-1]
            self.assertIn("推荐等级", result)
            self.assertIn("（新）", result)
            self.assertIn("（旧）", result)
            self.assertIn("近", result)
            self.assertIn("也近", result)
            store.close()


if __name__ == "__main__":
    unittest.main()

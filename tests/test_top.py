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
    sys.modules["astrbot.api"].logger = logging.getLogger("top-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object

from lifebuddy.chart_stats import (
    ChartStatRow,
    matching_level_charts,
    parse_package_stats,
)
from lifebuddy.store import BuddyStore
from lifebuddy.top_cmd import format_ranking, handle_top, parse_rank_args


class Event:
    def __init__(self, message: str, gid: str = "room"):
        self.message_str = message
        self.gid = gid

    def get_group_id(self):
        return self.gid

    def plain_result(self, text):
        return text


class ParseArgsTests(unittest.TestCase):
    def test_note_and_density(self):
        metric, level, err = parse_rank_args(["note", "13"])
        self.assertEqual((metric, level, err), ("note", 13, None))
        metric, level, err = parse_rank_args(["density", "8"])
        self.assertEqual((metric, level, err), ("density", 8, None))
        metric, level, err = parse_rank_args(["物量", "12"])
        self.assertEqual((metric, level, err), ("note", 12, None))

    def test_bad_args(self):
        self.assertIsNotNone(parse_rank_args([])[2])
        self.assertIsNotNone(parse_rank_args(["note"])[2])
        self.assertIsNotNone(parse_rank_args(["note", "x"])[2])


class MatchingTests(unittest.TestCase):
    def test_matches_each_diff(self):
        songs = [
            {"id": 1, "name": "a", "level": [11, 12, 13]},
            {"id": 2, "name": "b", "level": [13, 13, 14]},
            {"id": 3, "name": "c", "level": [10, 11, 12]},
        ]
        pairs = matching_level_charts(songs, 13)
        self.assertEqual([(int(s["id"]), d) for s, d in pairs], [(1, 2), (2, 0), (2, 1)])


class RankingFormatTests(unittest.TestCase):
    def _rows(self):
        return [
            ChartStatRow(1, "少", "A", 2, 12, "12", 100, 100000),
            ChartStatRow(2, "多", "B", 2, 12, "12", 500, 100000),
            ChartStatRow(3, "密", "C", 1, 12, "12", 200, 20000),
        ]

    def test_top_note(self):
        text = format_ranking("top", "note", 12, self._rows())
        self.assertIn("12 级 note 最多 Top 10", text)
        lines = text.splitlines()[1:]
        self.assertTrue(lines[0].startswith("1. 多"))
        self.assertIn("500", lines[0])
        self.assertTrue(lines[1].startswith("2. 密"))

    def test_bottom_density(self):
        text = format_ranking("bottom", "density", 12, self._rows())
        self.assertIn("density 最低", text)
        # 少: 100/100=1.0, 多: 500/100=5.0, 密: 200/20=10.0
        first = text.splitlines()[1]
        self.assertTrue(first.startswith("1. 少"))
        self.assertIn("1.00/s", first)


class PackageParseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path("/tmp/rbtest/500101531.rb")
        if not path.is_file():
            raise unittest.SkipTest("sample rb package missing")
        cls.data = path.read_bytes()

    def test_parse_crew_hard(self):
        stats = parse_package_stats(self.data)
        self.assertIn(2, stats)
        notes, end_ms = stats[2]
        self.assertEqual(notes, 643)
        self.assertEqual(end_ms, 120000)
        self.assertAlmostEqual(notes / (end_ms / 1000), 5.3583, places=3)


class StoreCacheTests(unittest.TestCase):
    def test_upsert_and_get(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "t.db")
            store.upsert_chart_note_stats(9, {0: (10, 1000), 2: (30, 2000)})
            got = store.get_chart_note_stats(9)
            self.assertEqual(got, {0: (10, 1000), 2: (30, 2000)})
            store.close()


class HandleTopTests(unittest.IsolatedAsyncioTestCase):
    async def test_usage_then_query_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "u.db")
            event = Event("/top")
            texts = [item async for item in handle_top(event, store, None, [])]
            self.assertEqual(len(texts), 1)
            self.assertIn("/top note", texts[0])
            store.close()

    async def test_emits_querying_then_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "t.db")
            store.upsert_chart_note_stats(1, {2: (900, 60000)})
            store.upsert_chart_note_stats(2, {2: (100, 60000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")
                kinds: list[str] = []

                async def fetch_catalog(self, kind, force=False):
                    self.kinds.append(kind)
                    return [
                        {"id": 1, "name": "多", "Charter": "A", "level": [0, 0, 13], "levelLabels": ["", "", "13"]},
                        {"id": 2, "name": "少", "Charter": "B", "level": [0, 0, 13], "levelLabels": ["", "", "13"]},
                    ]

            rbdx = FakeRbdx()
            event = Event("/top note 13")
            texts = [item async for item in handle_top(event, store, rbdx, ["note", "13"])]
            self.assertEqual(rbdx.kinds, ["custom"])
            self.assertEqual(texts[0], "正在查询")
            self.assertIn("1. 多 (H13)  900", texts[1])
            self.assertIn("2. 少 (H13)  100", texts[1])
            store.close()


if __name__ == "__main__":
    unittest.main()

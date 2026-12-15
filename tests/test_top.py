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
    CollectMeta,
    cache_coverage,
    catalog_needed_diffs,
    matching_level_charts,
    missing_chart_count,
    note_json_url_for,
    parse_note_json_header,
    parse_package_stats,
)
from lifebuddy.store import BuddyStore
from lifebuddy.top_cmd import (
    format_ranking,
    format_warm_result,
    handle_bottom,
    handle_top,
    parse_rank_args,
    parse_warm_args,
)


class Event:
    def __init__(self, message: str, gid: str = "room"):
        self.message_str = message
        self.gid = gid
        self.sent: list[str] = []

    def get_group_id(self):
        return self.gid

    def plain_result(self, text):
        return text

    async def send(self, text):
        self.sent.append(text)


class ParseArgsTests(unittest.TestCase):
    def test_note_and_density(self):
        metric, level, err = parse_rank_args(["note", "13"])
        self.assertEqual((metric, level, err), ("note", 13, None))
        metric, level, err = parse_rank_args(["density", "8"])
        self.assertEqual((metric, level, err), ("density", 8, None))
        metric, level, err = parse_rank_args(["物量", "12"])
        self.assertEqual((metric, level, err), ("note", 12, None))

    def test_all_charts_without_level(self):
        metric, level, err = parse_rank_args(["note"])
        self.assertEqual((metric, level, err), ("note", None, None))
        metric, level, err = parse_rank_args(["density"])
        self.assertEqual((metric, level, err), ("density", None, None))
        metric, level, err = parse_rank_args(["length"])
        self.assertEqual((metric, level, err), ("length", None, None))
        metric, level, err = parse_rank_args(["时长", "12"])
        self.assertEqual((metric, level, err), ("length", 12, None))

    def test_bad_args(self):
        self.assertIsNotNone(parse_rank_args([])[2])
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

    def test_matches_all_charts(self):
        songs = [
            {"id": 1, "level": [11, 12, 13]},
            {"id": 2, "level": [13, 13]},
        ]
        pairs = matching_level_charts(songs, None)
        self.assertEqual(
            [(int(s["id"]), d) for s, d in pairs],
            [(1, 0), (1, 1), (1, 2), (2, 0), (2, 1)],
        )

    def test_catalog_needed_all_and_level(self):
        songs = [
            {"id": 1, "level": [11, 12, 13]},
            {"id": 2, "level": [13, 13, 14]},
        ]
        self.assertEqual(catalog_needed_diffs(songs, None), {1: {0, 1, 2}, 2: {0, 1, 2}})
        self.assertEqual(catalog_needed_diffs(songs, 13), {1: {2}, 2: {0, 1}})


class WarmArgsTests(unittest.TestCase):
    def test_all_and_level(self):
        self.assertEqual(parse_warm_args([]), (None, None))
        self.assertEqual(parse_warm_args(["13"]), (13, None))
        self.assertIsNotNone(parse_warm_args(["x"])[1])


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

    def test_top_note_all(self):
        text = format_ranking("top", "note", None, self._rows())
        self.assertIn("全曲 note 最多 Top 10", text)
        self.assertTrue(text.splitlines()[1].startswith("1. 多"))

    def test_bottom_density(self):
        text = format_ranking("bottom", "density", 12, self._rows())
        self.assertIn("density 最低", text)
        first = text.splitlines()[1]
        self.assertTrue(first.startswith("1. 少"))
        self.assertIn("1.00/s", first)

    def test_top_length_dedupes_songs_and_shows_20(self):
        rows = [
            ChartStatRow(1, "短", "A", 0, 10, "10", 50, 30000),
            ChartStatRow(1, "短", "A", 2, 12, "12", 80, 30000),
            ChartStatRow(2, "长", "B", 2, 13, "13", 100, 180000),
            ChartStatRow(3, "中", "C", 1, 11, "11", 90, 90000),
        ]
        text = format_ranking("top", "length", None, rows)
        self.assertIn("全曲 length 最长 Top 20", text)
        lines = [line for line in text.splitlines()[1:] if line and not line.startswith("（")]
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("1. 长 (H13)"))
        self.assertIn("3:00.0", lines[0])
        self.assertTrue(lines[1].startswith("2. 中 (M11)"))
        self.assertTrue(lines[2].startswith("3. 短 (H12)"))
        # Same song must appear once.
        self.assertEqual(sum(1 for line in lines if "短" in line), 1)

    def test_bottom_length(self):
        rows = [
            ChartStatRow(1, "短", "A", 2, 12, "12", 80, 30000),
            ChartStatRow(2, "长", "B", 2, 13, "13", 100, 180000),
        ]
        text = format_ranking("bottom", "length", None, rows)
        self.assertIn("length 最短 Bottom 20", text)
        self.assertTrue(text.splitlines()[1].startswith("1. 短"))

    def test_meta_footer(self):
        meta = CollectMeta(3, 3, 1, 0, 2)
        text = format_ranking("top", "note", 12, self._rows(), meta)
        self.assertIn("统计 3/3", text)
        self.assertIn("本轮拉取 1", text)


class NoteJsonParseTests(unittest.TestCase):
    def test_header_matches_per_side_notes(self):
        raw = (
            b'{"header":1,"type":13,"startbpm":200,"length":124050,'
            b'"numnotes":1284,"numbpmchanges":0,"notes":[{"starttime":0}]}'
        )
        self.assertEqual(parse_note_json_header(raw), (642, 124050))

    def test_incomplete_header(self):
        self.assertIsNone(parse_note_json_header(b'{"length":1000}'))
        self.assertIsNone(parse_note_json_header(b""))

    def test_url_and_missing_count(self):
        rbdx = types.SimpleNamespace(
            settings=types.SimpleNamespace(rbdx_image_base="https://chilundui.com")
        )
        self.assertEqual(
            note_json_url_for(500101000, 2, rbdx),
            "https://chilundui.com/data/rbdx/level/raw/500101000/note_har.json",
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "m.db")
            store.upsert_chart_note_stats(1, {2: (1, 1)})
            needed = {1: {0, 1, 2}, 2: {2}}
            self.assertEqual(missing_chart_count(store, needed), 3)
            store.close()

    def test_live_json_matches_package(self):
        har = Path("/tmp/har.json")
        pkg = Path("/tmp/pkg.rb")
        if not har.is_file() or not pkg.is_file():
            raise unittest.SkipTest("sample note_har.json / pkg.rb missing")
        tip = parse_note_json_header(har.read_bytes()[:2048])
        self.assertEqual(tip, (642, 124050))
        stats = parse_package_stats(pkg.read_bytes(), diffs={2})
        self.assertEqual(stats[2], tip)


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

    def test_parse_only_requested_diff(self):
        stats = parse_package_stats(self.data, diffs={2})
        self.assertEqual(set(stats), {2})
        self.assertEqual(stats[2][0], 643)


class StoreCacheTests(unittest.TestCase):
    def test_upsert_and_get(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "t.db")
            store.upsert_chart_note_stats(9, {0: (10, 1000), 2: (30, 2000)})
            got = store.get_chart_note_stats(9)
            self.assertEqual(got, {0: (10, 1000), 2: (30, 2000)})
            self.assertEqual(store.chart_note_stats_counts(), (1, 2))
            store.close()

    def test_coverage(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "c.db")
            store.upsert_chart_note_stats(1, {0: (1, 1000), 1: (2, 1000), 2: (3, 1000)})
            needed = {1: {0, 1, 2}, 2: {2}}
            ready, total, missing = cache_coverage(store, needed)
            self.assertEqual((ready, total, missing), (1, 2, 1))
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

    async def test_emits_querying_then_result_via_send(self):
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
            self.assertEqual(rbdx.kinds.count("custom"), 2)
            self.assertEqual(texts, [])
            self.assertTrue(any("已缓存" in msg or "正在查询" in msg for msg in event.sent))
            ranking = event.sent[-1]
            self.assertIn("1. 多 (H13)  900", ranking)
            self.assertIn("2. 少 (H13)  100", ranking)
            store.close()

    async def test_all_charts_ranking(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "a.db")
            store.upsert_chart_note_stats(1, {0: (50, 60000), 1: (200, 60000), 2: (900, 60000)})
            store.upsert_chart_note_stats(2, {2: (100, 60000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [
                        {
                            "id": 1,
                            "name": "多",
                            "Charter": "A",
                            "level": [10, 11, 13],
                            "levelLabels": ["10", "11", "13"],
                        },
                        {
                            "id": 2,
                            "name": "少",
                            "Charter": "B",
                            "level": [0, 0, 12],
                            "levelLabels": ["", "", "12"],
                        },
                    ]

            event = Event("/top note")
            texts = [item async for item in handle_top(event, store, FakeRbdx(), ["note"])]
            self.assertEqual(texts, [])
            ranking = event.sent[-1]
            self.assertIn("全曲 note 最多", ranking)
            self.assertIn("1. 多 (H13)  900", ranking)
            self.assertIn("2. 多 (M11)  200", ranking)
            store.close()

    async def test_skips_placeholder_note_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "e.db")
            store.upsert_chart_note_stats(1, {2: (1, 60000)})
            store.upsert_chart_note_stats(2, {2: (80, 60000)})
            store.upsert_chart_note_stats(3, {2: (120, 60000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [
                        {"id": 1, "name": "空", "Charter": "A", "level": [0, 0, 12], "levelLabels": ["", "", "12"]},
                        {"id": 2, "name": "少", "Charter": "B", "level": [0, 0, 12], "levelLabels": ["", "", "12"]},
                        {"id": 3, "name": "多", "Charter": "C", "level": [0, 0, 12], "levelLabels": ["", "", "12"]},
                    ]

            event = Event("/bottom note 12")
            texts = [item async for item in handle_bottom(event, store, FakeRbdx(), ["note", "12"])]
            self.assertEqual(texts, [])
            ranking = event.sent[-1]
            self.assertNotIn("空", ranking)
            self.assertIn("1. 少 (H12)  80", ranking)
            self.assertIn("2. 多 (H12)  120", ranking)
            store.close()

    async def test_yield_fallback_without_send(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "t.db")
            store.upsert_chart_note_stats(1, {2: (900, 60000)})
            store.upsert_chart_note_stats(2, {2: (100, 60000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [
                        {"id": 1, "name": "多", "Charter": "A", "level": [0, 0, 13], "levelLabels": ["", "", "13"]},
                        {"id": 2, "name": "少", "Charter": "B", "level": [0, 0, 13], "levelLabels": ["", "", "13"]},
                    ]

            event = types.SimpleNamespace(
                message_str="/top note 13",
                plain_result=lambda text: text,
            )
            texts = [item async for item in handle_top(event, store, FakeRbdx(), ["note", "13"])]
            self.assertGreaterEqual(len(texts), 2)
            self.assertIn("正在查询", texts[0])
            self.assertIn("1. 多 (H13)  900", texts[1])
            store.close()

    async def test_warm_already_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "w.db")
            store.upsert_chart_note_stats(1, {2: (10, 1000)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [{"id": 1, "name": "a", "level": [0, 0, 13]}]

            event = Event("/top warm 13")
            texts = [item async for item in handle_top(event, store, FakeRbdx(), ["warm", "13"])]
            self.assertEqual(texts, [])
            self.assertTrue(any("已全部缓存" in msg for msg in event.sent))
            store.close()

    async def test_cache_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = BuddyStore(Path(tmp) / "s.db")
            store.upsert_chart_note_stats(1, {0: (1, 1), 1: (1, 1), 2: (1, 1)})

            class FakeRbdx:
                settings = types.SimpleNamespace(rbdx_image_base="https://chilundui.com")

                async def fetch_catalog(self, kind, force=False):
                    return [
                        {"id": 1, "level": [10, 11, 12]},
                        {"id": 2, "level": [10, 11, 12]},
                    ]

            event = Event("/top cache")
            texts = [item async for item in handle_top(event, store, FakeRbdx(), ["cache"])]
            self.assertEqual(texts, [])
            self.assertTrue(any("1/2" in msg and "还缺 1" in msg for msg in event.sent))
            store.close()

    def test_format_warm_result(self):
        text = format_warm_result(CollectMeta(9, 3, 2, 0, 1), level=None)
        self.assertIn("全部已发布谱", text)
        self.assertIn("本轮拉取 2", text)


if __name__ == "__main__":
    unittest.main()

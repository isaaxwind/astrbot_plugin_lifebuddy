from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import astrbot.api
except ImportError:
    for name in ("astrbot", "astrbot.api", "astrbot.api.event"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["astrbot.api"].logger = logging.getLogger("release-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object

from lifebuddy.rbdx import RbdxAPI, linked_catalog
from lifebuddy.release_cmd import USAGE, handle_release
from lifebuddy.settings import Settings
from lifebuddy.store import BuddyStore


class At:
    def __init__(self, qq):
        self.qq = qq


def song(sid, charter="Alice", levels=(5, 11, 12), tier="12.4"):
    return {
        "id": sid, "name": f"Song {sid}", "artist": f"Artist {sid}",
        "Charter": charter, "level": levels,
        "levelLabels": [str(levels[0]), str(levels[1]), tier],
    }


def with_sp(entry, level=12, label="12.10", author="Alice"):
    entry["special"] = {"ExtID": 1000 + entry["id"], "ExtLevel": level, "ExtLevelLabel": label}
    if author:
        entry["special"]["chartAuthor"] = author
    return entry


class ReleaseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = BuddyStore(Path(tmp.name) / "test.db")
        self.addCleanup(self.store.close)
        self.store.set_nick("123456", "Alice")
        self.store.add_charter_alias("987654", "Bob")
        self.store.add_charter_alias("987654", "Bobby")
        self.catalog = [with_sp(song(1)), song(2, "bob"), song(3, "Bobby"), song(4, "Bobcat")]
        self.api = RbdxAPI(Settings())
        self.api.fetch_catalog = AsyncMock(return_value=self.catalog)
        self.api.fetch_song_meta = AsyncMock(return_value=None)
        self.addAsyncCleanup(self.api.close)
        self.fetch = AsyncMock(return_value=None)
        p = patch("lifebuddy.chart_stats._fetch_note_json_stats", self.fetch)
        p.start()
        self.addCleanup(p.stop)

    async def query(self, args="", mentions=(), sender="123456"):
        event = SimpleNamespace(
            message_str=f"/release {args}".strip(),
            get_sender_id=lambda: sender, get_self_id=lambda: "900000",
            message_obj=SimpleNamespace(message=[At(q) for q in mentions]), plain_result=str,
        )
        results = [result async for result in handle_release(event, self.store, self.api)]
        self.assertEqual(len(results), 1)
        return results[0]

    async def test_overview_published_only_no_downloads(self):
        self.catalog.append(song(1))
        text = await self.query()
        self.api.fetch_catalog.assert_awaited_once_with("custom")
        self.assertEqual(text.splitlines()[0], "Alice的已发布 · 1 首")
        self.assertIn("Song 1 — Artist 1  B5 / M11 / H12.4 / SP12.10", text)
        self.assertEqual(text.count("Song "), 1)
        self.fetch.assert_not_awaited()

    async def test_mention_qq_and_alias_resolve_all_names_without_substrings(self):
        expected = await self.query("987654")
        self.assertEqual(expected.splitlines()[0], "Bob的已发布 · 2 首")
        self.assertIn("Song 2", expected)
        self.assertIn("Song 3", expected)
        self.assertNotIn("Song 4", expected)
        self.assertNotIn("Song 1", expected)
        self.assertEqual(await self.query("@Bob", ["987654"]), expected)
        self.assertEqual(await self.query("bOB"), expected)
        self.assertEqual(await self.query("", ["900000", "987654"]), expected)

    async def test_rendered_mention_with_spaces_and_qq_filter(self):
        self.store.upsert_chart_note_stats(2, {1: (500, 100000)})
        self.store.upsert_chart_note_stats(3, {1: (300, 100000)})
        text = await self.query("@A B(987654) 11", ["900000", "987654"])
        self.assertEqual(await self.query("987654 11"), text)
        self.assertEqual(await self.query("11", ["987654"]), text)
        self.assertLess(text.index("Song 3"), text.index("Song 2"))
        self.assertIn("M11 · 300 notes · 3.00/s", text)
        self.assertIn("平均等级 11", text)
        self.assertIn("平均 note 数 400.00", text)
        self.assertIn("平均密度 4.00/s", text)
        self.fetch.assert_not_awaited()

    async def test_sp_and_hard_same_level_distinct_sources_and_tier_average(self):
        self.fetch.side_effect = lambda _, url: (400, 80000) if "1001/" in url else (600, 100000)
        text = await self.query("12")
        paths = {c.args[1].split("/raw/")[1] for c in self.fetch.await_args_list}
        self.assertEqual(paths, {"1/note_har.json", "1001/note_bas.json"})
        self.assertLess(text.index("H12.4"), text.index("SP12.10"))
        self.assertEqual(text.count("Song 1 — Artist 1"), 2)
        self.assertIn("平均等级 12.7", text)
        self.assertIn("平均 note 数 500.00", text)
        self.assertIn("平均密度 5.50/s", text)
        self.assertEqual(await self.query("12"), text)
        self.assertEqual(self.fetch.await_count, 2)

    async def test_exact_tenth_tier_is_distinct_from_first_and_keeps_sp(self):
        self.catalog[:] = [with_sp(song(1, tier="12.1")), song(2, tier="12.10")]
        self.fetch.side_effect = lambda _, url: (400, 80000) if "1001/" in url else (600, 100000)
        text = await self.query("12.10")
        self.assertEqual(text.splitlines()[0], "Alice的已发布 · 12.10 级 · 2 张")
        self.assertLess(text.index("SP12.10"), text.index("H12.10"))
        self.assertIn("平均等级 12.10", text)
        self.assertIn("平均 note 数 500.00", text)
        self.assertEqual(self.fetch.await_count, 2)
        first = await self.query("12.1")
        self.assertIn("H12.1 ·", first)
        self.assertNotIn("12.10", first)
        self.assertEqual(self.fetch.await_count, 3)

    async def test_tier_for_other_member_uses_registered_name_not_sender(self):
        self.store.set_nick("987654", "多多")
        self.catalog[:] = [song(2, "Bobby", (4, 9, 14), "14.3"), song(3, "Bob")]
        self.store.upsert_chart_note_stats(2, {2: (480, 120000)})
        text = await self.query("@A B(987654) 14.3", ["900000", "987654"])
        self.assertEqual(text.splitlines()[0], "多多的已发布 · 14.3 级 · 1 张")
        self.assertEqual(text, await self.query("987654 14.3"))
        self.assertEqual(text, await self.query("Bob 14.3"))
        self.assertNotIn("Song 3", text)
        self.fetch.assert_not_awaited()

    async def test_numeric_tier_then_notes_with_untiered_last(self):
        tiers = ["12", "12.10", "12.9", "12.2", "12.2", "12.2"]
        self.catalog[:] = [song(i, tier=t) for i, t in enumerate(tiers, 1)]
        for sid, notes in enumerate([100, 200, 300, 500, 400], 1):
            self.store.upsert_chart_note_stats(sid, {2: (notes, 100000)})
        text = await self.query("12")
        self.assertEqual(text.splitlines()[0], "Alice的已发布 · 12 级 · 6 张")
        self.assertEqual([line.split()[2] for line in text.splitlines()[1:7]],
                         ["5", "4", "6", "3", "2", "1"])

    async def test_exact_zero_tier_does_not_match_untiered(self):
        self.catalog[:] = [song(1, levels=(4, 7, 14), tier="14"),
                           song(2, levels=(4, 7, 14), tier="14.0")]
        text = await self.query("14.0")
        self.assertNotIn("Song 1", text)
        self.assertIn("Song 2", text)
        self.assertIn("平均等级 14.0", text)

    async def test_limit_after_tier_filter_includes_target_name_and_scope(self):
        self.store.set_nick("987654", "多多")
        self.catalog[:] = [song(i, "Bob", (6, 11, 12), "12.10") for i in range(1, 32)]
        self.assertEqual(await self.query("987654 6"), "多多的已发布6级谱太多了！")
        self.assertEqual(await self.query("Bob 12.10"), "多多的已发布12.10级谱太多了！")
        self.fetch.assert_not_awaited()
        self.catalog[-1]["levelLabels"][2] = "12.1"
        self.assertIn("多多的已发布 · 12.10 级 · 30 张", await self.query("987654 12.10"))
        self.assertEqual(self.fetch.await_count, 30)

    async def test_four_equal_levels_count_four_and_preserve_zero_tier(self):
        entry = with_sp(song(1, levels=(14, 14, 14)), 14, "14.0")
        entry["levelLabels"] = ["14.1", "14.2", "14.3"]
        self.catalog[:] = [entry]
        self.store.upsert_chart_note_stats(1, {d: (400 - d * 50, 100000) for d in range(3)})
        self.store.upsert_chart_note_stats(1001, {0: (250, 100000)})
        text = await self.query("14")
        self.assertEqual(text.count("Song 1"), 4)
        self.assertIn("SP14.0", text)
        self.assertIn("平均 1.50 档", text)
        self.assertIn("平均 note 数 325.00", text)

    async def test_limit_per_result_not_per_author(self):
        self.catalog[:] = [song(i) for i in range(1, 31)]
        self.assertIn("30. Song 30", await self.query())
        self.catalog.append(song(31, levels=(3, 6, 12)))
        self.assertEqual(await self.query(), "Alice的已发布谱面太多了！")
        self.assertEqual(await self.query("12"), "Alice的已发布12级谱太多了！")
        self.fetch.assert_not_awaited()
        self.assertIn("30. Song 30", await self.query("11"))
        self.assertEqual(self.fetch.await_count, 30)

    async def test_sp_triggers_limit_only_in_level_view(self):
        self.catalog[:] = [with_sp(song(i)) for i in range(1, 17)]
        self.assertIn("16 首", await self.query())
        self.assertEqual(await self.query("12"), "Alice的已发布12级谱太多了！")
        self.fetch.assert_not_awaited()

    async def test_missing_stats_are_not_zeros_and_placeholder_is_excluded(self):
        self.catalog.extend([song(5), song(6)])
        self.store.upsert_chart_note_stats(1, {1: (500, 100000)})
        self.store.upsert_chart_note_stats(5, {1: (1, 100000)})
        text = await self.query("11")
        self.assertNotIn("Song 5", text)
        self.assertIn("Song 6", text)
        self.assertIn("物量暂缺", text)
        self.assertIn("平均 note 数 500.00", text)
        self.assertIn("1/2", text)

    async def test_shared_and_per_difficulty_credits(self):
        self.catalog[:] = [
            song(1, "Alice(B/H) Bob(M)"), song(2, "B/M：Bob H：Alice"),
            song(3, "Alice（M：Bob）"), song(4, "Alice & Bob"), song(5, "Alicex"),
        ]
        self.assertEqual((await self.query("11")).count("Song "), 0)
        self.assertEqual((await self.query("987654 11")).count("Song "), 3)
        self.assertEqual((await self.query("12")).count("Song "), 3)
        self.assertEqual((await self.query("987654 12")).count("Song "), 0)

    async def test_numeric_alias_and_multiple_aliases_do_not_duplicate_a_chart(self):
        self.store.add_charter_alias("987654", "54")
        self.catalog[:] = [song(1, "54(B/H) Bobby(M)"), song(2, "154")]
        self.assertEqual((await self.query("54")).count("Song "), 1)
        self.assertEqual(await self.query("54"), await self.query("987654"))

    async def test_votum_independent_sp_author_in_overview_filter_and_averages(self):
        primary = song(500100052, "饱满", (5, 10, 14), "14.3")
        primary["name"] = "Votum stellarum"
        primary["special"] = {"ExtID": 500100928, "ExtLevel": 14, "ExtLevelLabel": "14.2"}
        self.catalog[:] = [primary]
        self.api.fetch_song_meta.return_value = {
            "songId": 500100928, "chartAuthor": "清泉", "creator": "饱满",
        }
        self.store.set_nick("123456", "饱满")
        self.store.set_nick("987654", "清泉")
        self.store.upsert_chart_note_stats(500100052, {2: (781, 127000), 3: (999, 100000)})
        self.store.upsert_chart_note_stats(500100928, {0: (764, 134700)})
        self.assertIn("H14.3", await self.query("14.3"))
        self.api.fetch_song_meta.assert_not_awaited()
        main, special = await asyncio.gather(self.query(), self.query("987654"))
        self.assertTrue(main.endswith("B5 / M10 / H14.3"))
        self.assertIn("Votum stellarum", special)
        self.assertTrue(special.endswith("  SP14.2"))
        for arg, keep, exclude, notes in [
            ("14", "H14.3", "SP14.2", 781), ("987654 14", "SP14.2", "H14.3", 764),
        ]:
            text = await self.query(arg)
            self.assertIn(keep, text)
            self.assertNotIn(exclude, text)
            self.assertIn(f"平均 note 数 {notes}.00", text)
        self.assertNotIn("Votum", await self.query("14.2"))
        self.assertIn("SP14.2", await self.query("@清泉(987654) 14.2", ["987654"]))
        self.api.fetch_song_meta.assert_awaited_once_with(500100928)
        self.fetch.assert_not_awaited()

    async def test_four_different_authors_same_level_and_tier(self):
        entry = with_sp(song(1, "B:Alice M:Bob H:Carol", (12, 12, 12)), 12, "12.4", "Dave")
        entry["levelLabels"] = ["12.4"] * 3
        self.catalog[:] = [entry]
        self.store.set_nick("333333", "Carol")
        self.store.set_nick("444444", "Dave")
        self.store.upsert_chart_note_stats(1, {i: (100 * (i+1), 100000) for i in range(3)})
        self.store.upsert_chart_note_stats(1001, {0: (400, 100000)})
        for qq, color, notes in [
            ("123456", "B", 100), ("987654", "M", 200),
            ("333333", "H", 300), ("444444", "SP", 400),
        ]:
            self.assertTrue((await self.query(qq)).endswith(f"  {color}12.4"))
            result = await self.query(f"{qq} 12.4")
            self.assertIn(f"{color}12.4 · {notes} notes", result)
            self.assertIn("· 1 张", result)
            self.assertIn(f"平均 note 数 {notes}.00", result)
        self.api.fetch_song_meta.assert_not_awaited()

    async def test_unmarked_collaborations_are_not_guessed_or_split_by_position(self):
        self.catalog[:] = [
            song(1, "Alice/Bob/Carol"), song(2, "Alice、Bob、Carol"), song(3, "Alice & Bob"),
            song(4, "AliceVSCarol"), song(5, "Bob feat.Alice"),
            with_sp(song(6, "Alice & Bob"), author="Bob"),
        ]
        self.assertNotIn("Song ", await self.query())
        self.assertEqual((await self.query("987654")).splitlines()[1:],
                         ["1. Song 6 — Artist 6  SP12.10"])

    async def test_missing_special_credit_never_inherits_main_or_uploader(self):
        self.catalog[:] = [with_sp(song(1), author=None)]
        self.api.fetch_song_meta.side_effect = TimeoutError
        text = await self.query()
        self.assertIn("B5 / M11 / H12.4", text)
        self.assertNotIn("SP12.10", text)
        self.assertIn("未计入", text)
        self.assertNotIn("Song 1", await self.query("12.10"))
        self.api.fetch_song_meta.assert_awaited_once()
        self.api._sp_meta[1001] = (0, None)
        self.api.fetch_song_meta.side_effect = None
        self.api.fetch_song_meta.return_value = {"songId": 1001, "creator": "Alice"}
        self.assertNotIn("SP12.10", await self.query())
        self.fetch.assert_not_awaited()

    async def test_flat_special_link_and_standalone_rows_are_not_extra_bmh_charts(self):
        primary = dict(song(1), hasSpecial=True, specialID="66")
        sp = song(66, "Bob", (14, 14, 14))
        sp["levelLabels"] = ["14.2"] * 3
        self.catalog[:] = linked_catalog([sp, primary])
        self.assertEqual(len(self.catalog), 1)
        self.assertTrue((await self.query("Bob")).endswith("  SP14.2"))
        self.assertNotIn("SP", await self.query())
        self.api.fetch_song_meta.assert_not_awaited()

    async def test_flat_link_only_fetches_separate_sp_row_and_skips_disabled_links(self):
        self.catalog[:] = [dict(song(1), hasSpecial=1, specialID=123),
                           dict(song(2), hasSpecial=False, specialID=456)]
        self.api.fetch_song_meta.return_value = {
            "songId": 123, "chartAuthor": "Bob",
            "difficulties": [{"difficulty": 0, "level": 1},
                             {"difficulty": 3, "level": 14, "levelLabel": "14.3"}],
        }
        self.assertTrue((await self.query("987654")).endswith("  SP14.3"))
        self.api.fetch_song_meta.assert_awaited_once_with(123)

    async def test_limit_uses_owned_difficulties_only(self):
        self.catalog[:] = [with_sp(song(i), author="Bob") for i in range(1, 17)]
        self.assertIn("· 16 张", await self.query("12"))
        self.assertIn("· 16 张", await self.query("987654 12"))

    async def test_separators_between_explicit_tags_do_not_change_ownership(self):
        self.catalog[:] = [song(1, "Alice(B)/Bob(M)/Carol(H)"), song(2, "B:Alice/M:Bob/H:Carol"),
                           song(3, "Alice(B)、Bob(M)、Carol(H)")]
        for name, label in [("Alice", "B5"), ("Bob", "M11"), ("Carol", "H12.4")]:
            self.store.set_nick("123456", name)
            result = await self.query()
            self.assertEqual([line.split()[-1] for line in result.splitlines()[1:]], [label] * 3)

    async def test_explicit_difficulty_fields_override_package_name(self):
        entry = song(1, "Alice")
        entry["difficulties"] = [{"difficulty": 1, "chartAuthor": "Bob"}]
        self.catalog[:] = [entry]
        self.assertTrue((await self.query()).endswith("  B5 / H12.4"))
        self.assertTrue((await self.query("Bob")).endswith("  M11"))

    async def test_wrong_package_and_unmarked_collaboration_not_credited_to_sp(self):
        self.catalog[:] = [with_sp(song(1), author=None), with_sp(song(2), author="Alice、Bob")]
        self.api.fetch_song_meta.return_value = {"songId": 1, "chartAuthor": "Alice"}
        self.assertNotIn("SP12.10", await self.query())
        self.assertNotIn("SP12.10", await self.query("Bob"))

    async def test_switching_sp_ids_changes_author_and_note_source(self):
        self.catalog[:] = [dict(song(1), hasSpecial=True, specialID=501)]
        self.api.fetch_song_meta.side_effect = [
            {"songId": 501, "level": 14, "subdiff": 11, "chartAuthor": "Bob"},
            {"songId": 502, "level": 14, "subdiff": 11, "chartAuthor": "Alice"},
        ]
        self.fetch.side_effect = [(300, 60000), (600, 60000)]
        self.assertIn("SP14.3 · 300 notes", await self.query("Bob 14.3"))
        self.catalog[0]["specialID"] = 502
        self.assertNotIn("SP14.3", await self.query("Bob 14.3"))
        self.assertIn("SP14.3 · 600 notes", await self.query("14.3"))
        self.assertEqual([call.args[1].split("/raw/")[1] for call in self.fetch.await_args_list],
                         ["501/note_bas.json", "502/note_bas.json"])

    async def test_untiered_chart_counts_towards_notes_but_does_not_invent_a_tier(self):
        self.catalog[:] = [song(1, tier="12"), song(2, tier="12.10")]
        self.store.upsert_chart_note_stats(1, {2: (500, 100000)})
        self.store.upsert_chart_note_stats(2, {2: (700, 100000)})
        text = await self.query("12")
        self.assertIn("平均等级 12.10（有档位 1 张）", text)
        self.assertIn("平均 note 数 600.00", text)

    async def test_invalid_queries_and_missing_member_do_not_fetch(self):
        for arg in ("0", "21", "12.", "12.1.0", "987654 11 12", "abc"):
            self.assertEqual(await self.query(arg), USAGE)
        self.assertIn("一位", await self.query("", ["222222", "333333"]))
        self.assertIn("/nick alias add", await self.query("888888"))
        self.store.add_charter_alias("123456", "Bob")
        self.assertIn("多人", await self.query("Bob"))
        self.api.fetch_catalog.assert_not_awaited()

    async def test_no_match_and_unavailable_catalog(self):
        self.assertEqual("没有找到Alice的已发布16级谱", await self.query("16"))
        self.api.fetch_catalog.return_value = []
        self.assertIn("Alice的已发布谱面暂时查不到", await self.query())
        self.api.fetch_catalog.side_effect = TimeoutError
        self.assertIn("Alice的已发布谱面暂时查不到", await self.query())

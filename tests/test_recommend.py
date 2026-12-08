from __future__ import annotations

import logging
import random
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import astrbot.api  # noqa: F401
except ImportError:
    for name in ("astrbot", "astrbot.api", "astrbot.api.event"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["astrbot.api"].logger = logging.getLogger("recommend-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object

from lifebuddy.recommend import (
    chart_options,
    eligible_charts,
    handle_recommend,
    pick_exact,
    pick_loose,
)


def song(sid, name, charter, hard, *, basic=0, medium=0, subdiff=None, sp=None):
    data = {"id": sid, "name": name, "Charter": charter, "level": [basic, medium, hard]}
    if subdiff is not None:
        data["subdiff"] = subdiff
    if sp is not None:
        data["special"] = {"ExtLevel": sp}
    return data


class Event:
    def __init__(self, message: str, gid: str = "room"):
        self.message_str = message
        self.gid = gid

    def get_group_id(self):
        return self.gid

    def plain_result(self, text):
        return text


class FakeRbdx:
    def __init__(self, catalogs):
        self.catalogs = catalogs
        self.kinds = []

    async def fetch_catalog(self, kind, force=False):
        self.kinds.append(kind)
        return list(self.catalogs.get(kind, []))


class Settings:
    def allow_catalog(self, group_id, kind):
        return group_id == "room" and kind in {"test", "test_all"}


INNER = [
    song(1, "十一", "Dora", 11),
    song(2, "十二", "清泉", 12),
    song(3, "十三", "Neko", 13),
    song(4, "十四", "Arc", 14),
    song(5, "太难", "Boss", 16),
    song(6, "韩国歌", "Ixz&", 10),
]
BRIT = [song(8, "英国歌", "MENDES", 12)]


class RecommendPickTests(unittest.TestCase):
    def test_drops_level_15_and_up_and_korean_charters(self):
        charts = eligible_charts(
            [
                song(1, "高", "A", 15),
                song(2, "刚好", "B", 14, subdiff=[0, 0, 10]),
                song(3, "韩国", "IXZ&", 12),
                song(4, "全角", "Ixz＆", 11),
                song(5, "SP", "C", 16, sp=13),
                song(6, "低难", "D", 0, basic=11, medium=12),
                song(7, "看hard", "E", 9, basic=15, medium=14),
            ],
            include_korean=False,
        )
        self.assertEqual([chart.name for chart in charts], ["刚好", "看hard"])
        self.assertEqual(charts[0].level_text, "14.2")
        self.assertEqual(charts[1].level, 9)

    def test_loose_pick_uses_four_distinct_charters_at_14_or_below(self):
        songs = [
            song(1, "甲", "A", 10, basic=16),
            song(2, "乙", "A", 11),
            song(3, "丙", "B", 12),
            song(4, "丁", "C", 8),
            song(5, "戊", "D", 14),
            song(6, "己", "E", 15),
            song(7, "低难", "F", 0, basic=12, medium=13),
        ]
        charts = eligible_charts(songs, include_korean=False)
        picked = pick_loose(charts, random.Random(1))
        self.assertIsNotNone(picked)
        self.assertEqual(len(picked), 4)
        self.assertEqual(len({chart.charter_key for chart in picked}), 4)
        self.assertEqual(len({chart.song_id for chart in picked}), 4)
        self.assertTrue(all(chart.level <= 14 for chart in picked))
        self.assertNotIn("己", [chart.name for chart in picked])
        self.assertNotIn("低难", [chart.name for chart in picked])
        names = {chart.name for chart in picked}
        self.assertTrue({"丙", "丁", "戊"} <= names)
        self.assertEqual(len(names & {"甲", "乙"}), 1)
        folded = eligible_charts(
            [
                song(11, "大", "Dora", 10),
                song(12, "小", "dora", 11),
                song(13, "三", "B", 12),
                song(14, "四", "C", 13),
                song(15, "五", "D", 9),
            ],
            include_korean=False,
        )
        again = pick_loose(folded, random.Random(2))
        self.assertEqual(len({chart.name for chart in again} & {"大", "小"}), 1)

    def test_exact_pick_takes_11_12_and_two_from_13_or_14(self):
        songs = [
            song(1, "十一甲", "A", 11),
            song(2, "十三甲", "A", 13),
            song(3, "十三乙", "B", 13),
            song(4, "十四丙", "C", 14),
            song(5, "十二", "D", 12),
            song(6, "十五", "E", 15),
            song(7, "只有低难", "F", 0, basic=11, medium=14),
        ]
        charts = eligible_charts(songs, include_korean=False)
        for seed in range(30):
            picked = pick_exact(charts, random.Random(seed))
            self.assertIsNotNone(picked, seed)
            self.assertEqual([chart.level for chart in picked], [11, 12, 13, 14])
            self.assertEqual([chart.name for chart in picked], ["十一甲", "十二", "十三乙", "十四丙"])

    def test_exact_pick_allows_two_13s_or_two_14s(self):
        two_13 = eligible_charts(
            [
                song(1, "十一", "A", 11),
                song(2, "十二", "B", 12),
                song(3, "甲", "C", 13),
                song(4, "乙", "D", 13),
            ],
            include_korean=False,
        )
        two_14 = eligible_charts(
            [
                song(1, "十一", "A", 11),
                song(2, "十二", "B", 12),
                song(3, "甲", "C", 14),
                song(4, "乙", "D", 14),
            ],
            include_korean=False,
        )
        self.assertEqual([chart.level for chart in pick_exact(two_13, random.Random(0))], [11, 12, 13, 13])
        self.assertEqual([chart.level for chart in pick_exact(two_14, random.Random(0))], [11, 12, 14, 14])

    def test_exact_pick_returns_none_when_high_levels_cannot_fill_two_slots(self):
        charts = eligible_charts(
            [song(1, "十一", "A", 11), song(2, "十二", "B", 12), song(3, "十三", "C", 13)],
            include_korean=False,
        )
        self.assertIsNone(pick_exact(charts, random.Random(0)))
        basic_only = eligible_charts(
            [song(1, "十一", "A", 0, basic=11), song(2, "十四", "B", 0, medium=14)],
            include_korean=False,
        )
        self.assertEqual(basic_only, [])

    def test_chart_options_skip_blank_charter(self):
        self.assertEqual(chart_options(song(1, "无名", "  ", 12)), [])


class RecommendCommandTests(unittest.IsolatedAsyncioTestCase):
    async def reply(self, message, catalogs=None, gid="room"):
        rbdx = FakeRbdx(catalogs if catalogs is not None else {"test": INNER, "test_all": INNER + BRIT})
        event = Event(message, gid=gid)
        texts = [item async for item in handle_recommend(event, rbdx, Settings())]
        return texts, rbdx

    async def test_default_uses_inner_catalog_and_hides_korean(self):
        texts, rbdx = await self.reply("/recommend")
        self.assertEqual(rbdx.kinds, ["test"])
        text = texts[0]
        self.assertTrue(text.startswith("散包\n"))
        self.assertIn("十一  11  Dora", text)
        self.assertIn("十二  12  清泉", text)
        self.assertIn("十三  13  Neko", text)
        self.assertIn("十四  14  Arc", text)
        self.assertNotIn("韩国歌", text)
        self.assertNotIn("英国歌", text)
        self.assertNotIn("太难", text)

    async def test_exact_is_one_of_each_level(self):
        texts, _rbdx = await self.reply("/recommend exact")
        lines = texts[0].splitlines()
        self.assertEqual(lines[0], "散包 exact")
        self.assertIn("11  Dora", lines[1])
        self.assertIn("12  清泉", lines[2])
        self.assertIn("13  Neko", lines[3])
        self.assertIn("14  Arc", lines[4])

    async def test_all_includes_brit_and_korean(self):
        catalogs = {
            "test": [song(1, "普通", "Dora", 10)],
            "test_all": [
                song(1, "普通", "Dora", 10),
                song(2, "韩国歌", "Ixz&", 11),
                song(3, "英国歌", "MENDES", 12),
                song(4, "另一首", "清泉", 13),
            ],
        }
        texts, rbdx = await self.reply("/recommend all", catalogs)
        self.assertEqual(rbdx.kinds, ["test_all"])
        text = texts[0]
        self.assertTrue(text.startswith("散包（含英国人、韩国人）"))
        self.assertIn("韩国歌  11  Ixz&", text)
        self.assertIn("英国歌  12  MENDES", text)

    async def test_all_exact_can_use_brit_and_korean_levels(self):
        catalogs = {
            "test_all": [
                song(1, "韩国歌", "Ixz&", 11),
                song(2, "英国歌", "MENDES", 12),
                song(3, "十三", "Dora", 13),
                song(4, "十四", "清泉", 14),
            ]
        }
        texts, rbdx = await self.reply("/recommend exact all", catalogs)
        self.assertEqual(rbdx.kinds, ["test_all"])
        self.assertEqual(
            texts[0],
            "\n".join(
                [
                    "散包 exact（含英国人、韩国人）",
                    "1. 韩国歌  11  Ixz&",
                    "2. 英国歌  12  MENDES",
                    "3. 十三  13  Dora",
                    "4. 十四  14  清泉",
                ]
            ),
        )

    async def test_closed_outside_wip_group_and_bad_usage(self):
        texts, rbdx = await self.reply("/recommend", gid="outside")
        self.assertEqual(texts, ["本群未开这类谱"])
        self.assertEqual(rbdx.kinds, [])
        texts, _rbdx = await self.reply("/recommend arcade")
        self.assertTrue(texts[0].startswith("/recommend  从内测谱 Hard 里随机 4 首"))

    async def test_reports_missing_exact_level(self):
        catalogs = {"test": [song(1, "十一", "A", 11), song(2, "十二", "B", 12)]}
        texts, _rbdx = await self.reply("/recommend exact", catalogs)
        self.assertEqual(texts, ["13 或 14 级凑不满两首"])

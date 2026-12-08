from __future__ import annotations

import logging
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    import astrbot.api  # noqa: F401
except ImportError:
    for name in ("astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.message_components"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["astrbot.api"].logger = logging.getLogger("recent-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object
    sys.modules["astrbot.api.message_components"].At = object
    sys.modules["astrbot.api.message_components"].Image = object
    sys.modules["astrbot.api.message_components"].Plain = object

from lifebuddy.rb_cmd import _recent_text


def play(**extra):
    data = {
        "title": "猫侍の逆襲",
        "artist": "猫叉Master",
        "difficultyLabel": "H",
        "level": 12,
        "score": 1000000,
        "ar": 12.5,
        "rank": "AAA",
    }
    data.update(extra)
    return data


class RecentTextTests(unittest.TestCase):
    def test_shows_played_at_down_to_the_minute(self):
        text = _recent_text(play(playedAt="2026-11-03 19:36:38"))
        self.assertEqual(
            text,
            "猫侍の逆襲\n猫叉Master\nH12  1000000  AR 12.5  AAA\n2026-11-03 19:36",
        )

    def test_accepts_iso_and_converts_utc_to_shanghai(self):
        text = _recent_text(play(playedAt="2026-11-03T11:36:38Z"))
        self.assertTrue(text.endswith("2026-11-03 19:36"))

    def test_omits_the_line_when_the_time_is_missing(self):
        text = _recent_text(play())
        self.assertNotIn("2026", text)
        self.assertTrue(text.endswith("AAA"))

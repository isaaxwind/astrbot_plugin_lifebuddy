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
    sys.modules["astrbot.api"].logger = logging.getLogger("pack-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object

from lifebuddy.pack import handle_pack
from lifebuddy.store import BuddyStore


class Event:
    def __init__(self, message: str, gid: str = "room", role: str = "member"):
        self.message_str = message
        self.gid = gid
        self.role = role

    def get_group_id(self):
        return self.gid

    def get_sender_id(self):
        return "100"

    def get_sender_name(self):
        return "组员"

    def plain_result(self, text):
        return text


class Runtime:
    def __init__(self, store: BuddyStore):
        self.store = store
        self.settings = types.SimpleNamespace(allow_restricted=lambda gid: gid == "room")
        self.context = None


class PackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = BuddyStore(Path(self.tmp.name) / "lifebuddy.db")
        self.runtime = Runtime(self.store)

    async def asyncTearDown(self):
        self.store.close()
        self.tmp.cleanup()

    async def command(self, message: str, *, gid: str = "room", role: str = "member"):
        args = message.split()[2:]
        event = Event(message, gid=gid, role=role)
        return [item async for item in handle_pack(event, self.runtime, args)]

    async def test_members_see_only_the_next_four(self):
        for name in ("大展望", "猫又包", "ESTI包", "散包", "NOSTALGIA包"):
            self.store.add_pack(name)
        self.store.add_pack_song(1, "pray nightly", "12", "Dora")
        text = (await self.command("/rb pack"))[0]
        self.assertTrue(text.startswith("接下来 4 个包"))
        self.assertIn("1. 大展望  1首", text)
        self.assertIn("4. 散包  0首", text)
        self.assertNotIn("NOSTALGIA包", text)
        detail = (await self.command("/rb pack 1"))[0]
        self.assertIn("pray nightly  12  Dora", detail)
        self.assertEqual(await self.command("/rb pack 5"), ["只能看接下来 4 个。/rb pack"])
        self.assertEqual(await self.command("/rb pack add 隐藏包"), ["只有管理员能改排包"])

    async def test_admin_adds_song_with_spaces_and_releases_pack(self):
        added = (await self.command("/rb pack add 大展望！", role="admin"))[0]
        self.assertEqual(added, "已加 1. 大展望！")
        song = (
            await self.command("/rb pack song 1 12 Dora WORLD COLOR", role="admin")
        )[0]
        self.assertIn("WORLD COLOR  12  Dora", song)
        for name in ("猫又包", "ESTI包", "散包", "NOSTALGIA包"):
            self.store.add_pack(name)
        preview = (await self.command("/rb pack"))[0]
        self.assertNotIn("NOSTALGIA包", preview)
        self.assertEqual(
            (await self.command("/rb pack done 1", role="admin"))[0],
            "已发 1. 大展望！",
        )
        after = (await self.command("/rb pack"))[0]
        self.assertIn("1. 猫又包", after)
        self.assertIn("4. NOSTALGIA包", after)
        self.assertNotIn("大展望", after)

    async def test_admin_can_list_and_reorder_the_whole_queue(self):
        self.store.add_pack("先发")
        self.store.add_pack("后发")
        whole = (await self.command("/rb pack all", role="admin"))[0]
        self.assertTrue(whole.startswith("排包 2 个"))
        self.assertEqual(await self.command("/rb pack all"), ["只有管理员能看全部"])
        self.assertEqual((await self.command("/rb pack down 1", role="admin"))[0], "已挪到 2. 先发")
        ordered = self.store.list_packs()
        self.assertEqual([pack.name for pack in ordered], ["后发", "先发"])

    async def test_closed_outside_the_group(self):
        self.store.add_pack("大展望")
        self.assertEqual(await self.command("/rb pack", gid="outside"), ["排包只在组内群看"])
        self.assertEqual(await self.command("/rb pack", gid=""), ["排包在组内群看"])
        self.assertIn("大展望", (await self.command("/rb pack", gid="", role="admin"))[0])

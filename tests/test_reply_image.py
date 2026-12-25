from __future__ import annotations

import base64
import io
import logging
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from PIL import Image as PILImage

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
try:
    from astrbot.api.message_components import Image, Reply
except ImportError:
    class Image(SimpleNamespace):
        pass

    class Reply(SimpleNamespace):
        pass

    for name in ("astrbot", "astrbot.api", "astrbot.api.event", "astrbot.api.message_components"):
        sys.modules.setdefault(name, types.ModuleType(name))
    sys.modules["astrbot.api"].logger = logging.getLogger("reply-test")
    sys.modules["astrbot.api.event"].AstrMessageEvent = object
    sys.modules["astrbot.api.message_components"].Image = Image

from lifebuddy.image_cache import ImageCache
from lifebuddy.reply_image import pending_qq_images, recover_qq_reply_images


def png(color):
    buf = io.BytesIO()
    PILImage.new("RGB", (2, 2), color).save(buf, "PNG")
    return buf.getvalue()


URL = "https://gchat.qpic.cn/download?fileid=test"


class ReplyImageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = ImageCache(Path(tmp.name) / "images")
        self.reply = Reply(id="123", chain=[Image(file="abc.png", url=URL)])
        self.image = self.reply.chain[0]
        self.call = AsyncMock(return_value={})
        self.event = SimpleNamespace(
            get_messages=lambda: [self.reply],
            get_self_id=lambda: "42",
            bot=SimpleNamespace(call_action=self.call),
            track_temporary_local_file=lambda p: self.addCleanup(Path(p).unlink, missing_ok=True),
            set_extra=Mock(), stop_event=Mock(), plain_result=str, send=AsyncMock(),
        )

    async def recover(self):
        pending = list(pending_qq_images(self.event))
        await recover_qq_reply_images(self.event, self.cache, pending)

    async def test_cached_quote_replaces_all_refs_without_network(self):
        data = png("red")
        self.cache.put("123", data)
        await self.recover()
        self.call.assert_not_awaited()
        self.assertEqual(self.image.file, self.image.url)
        self.assertEqual(self.image.path, self.image.url)
        self.assertEqual(Path(self.image.url).read_bytes(), data)
        if hasattr(self.image, "convert_to_file_path"):
            # 与 AstrBot 构建引用附件时使用相同的解析入口。
            self.assertEqual(Path(await self.image.convert_to_file_path()).read_bytes(), data)
        self.event.set_extra.assert_called_once_with("lifebuddy_reply_recovered", True)
        self.assertEqual(list(pending_qq_images(self.event)), [])
        self.event.send.assert_not_awaited()

    async def test_corrupt_cache_falls_back_to_napcat_file(self):
        self.cache.put("123", b"invalid")
        path = self.cache.root.parent / "napcat.png"
        path.write_bytes(png("blue"))
        self.call.return_value = {"data": {"file": str(path), "url": URL}}
        await self.recover()
        self.call.assert_awaited_once_with("get_image", file="abc.png", self_id="42")
        self.assertEqual(Path(self.image.url).read_bytes(), path.read_bytes())
        self.assertNotEqual(Path(self.image.url), path)

    async def test_multi_image_does_not_repeat_first_cached_image(self):
        self.cache.put("123", png("white"))
        self.reply.chain.append(Image(file="def.png", url=URL))
        pictures = [png("red"), png("blue")]
        self.call.side_effect = [{"base64": base64.b64encode(data).decode()} for data in pictures]
        await self.recover()
        self.assertEqual([Path(i.url).read_bytes() for i in self.reply.chain], pictures)
        self.assertEqual(
            [call.kwargs["file"] for call in self.call.await_args_list], ["abc.png", "def.png"]
        )

    async def test_unavailable_image_stops_before_agent_and_requests_resend(self):
        self.call.side_effect = TimeoutError
        await self.recover()
        self.event.stop_event.assert_called_once()
        self.event.send.assert_awaited_once()
        self.assertIn("重新发", self.event.send.await_args.args[0])
        self.event.set_extra.assert_not_called()

    async def test_stale_url_without_file_is_not_retried(self):
        self.call.return_value = {"url": URL}
        await self.recover()
        self.event.stop_event.assert_called_once()
        self.event.send.assert_awaited_once()

    def test_direct_local_and_non_qq_images_are_untouched(self):
        self.reply.chain = [
            Image(file="ok.jpg", url="/tmp/ok.jpg"),
            Image(file="other", url="https://gchat.qpic.cn.example.org/download"),
        ]
        self.event.get_messages = lambda: [self.reply, self.image]
        self.assertEqual(list(pending_qq_images(self.event)), [])

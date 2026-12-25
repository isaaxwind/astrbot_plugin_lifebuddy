"""在 AstrBot 构建模型请求前恢复预处理未能落盘的 QQ 引用图。"""

from __future__ import annotations

import asyncio
import base64
import io
from collections.abc import Iterator
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.message_components import Image
from PIL import Image as PILImage

from .identity import _image_suffix, self_id, stop_event
from .image_cache import ImageCache
from .symmetry import _is_image, _is_media, _is_reply, _open_local_ref, _write_temp


def pending_qq_images(event: AstrMessageEvent) -> Iterator[tuple[Image, str]]:
    # 预处理成功时 url 已变成本地路径。只接管仍指向 QQ 下载站的引用图。
    for reply in event.get_messages():
        if not _is_reply(reply):
            continue
        media = [part for part in reply.chain or [] if _is_media(part)]
        # 旧缓存每条消息只存一个媒体文件，多图时无法确定它对应哪一张。
        cache_id = str(reply.id) if len(media) == 1 and reply.id else ""
        for image in media:
            if not _is_image(image):
                continue
            ref = image.url or image.file or ""
            if ref.startswith(("https://gchat.qpic.cn/", "http://gchat.qpic.cn/")):
                yield image, cache_id


def _verified_image(data: bytes) -> bytes | None:
    try:
        with PILImage.open(io.BytesIO(data)) as image:
            if image.format not in {"JPEG", "PNG", "GIF", "WEBP"}:
                return None
            image.verify()
        return data
    except (OSError, ValueError, SyntaxError, PILImage.DecompressionBombError):
        return None


async def _recover(
    event: AstrMessageEvent, image: Image, cache: ImageCache, cache_id: str
) -> bytes | None:
    if cache_id:
        try:
            data = await asyncio.to_thread(cache.get, cache_id)
            if data and await asyncio.to_thread(_verified_image, data):
                return data
        except OSError:
            pass

    # OneBot 的 file 是图片标识。让 NapCat 读取原文件，避免再次请求失效的 URL。
    file_id = image.file
    if not file_id or "://" in file_id:
        return None
    bot_id = self_id(event)
    routing = {"self_id": bot_id} if bot_id else {}
    response = await event.bot.call_action("get_image", file=file_id, **routing)
    if not isinstance(response, dict):
        return None
    body = response.get("data") or response
    if not isinstance(body, dict):
        return None
    if body.get("base64"):
        data = base64.b64decode(body["base64"], validate=True)
        return await asyncio.to_thread(_verified_image, data)
    path = _open_local_ref(body.get("file") or body.get("path") or "")
    if path:
        data = await asyncio.to_thread(Path(path).read_bytes)
        return await asyncio.to_thread(_verified_image, data)
    return None


async def recover_qq_reply_images(
    event: AstrMessageEvent, cache: ImageCache, pending: list[tuple[Image, str]]
) -> None:
    async def recover_all() -> bool:
        for image, cache_id in pending:
            data = await _recover(event, image, cache, cache_id)
            if not data:
                return False
            path = _write_temp(data, _image_suffix(data))
            event.track_temporary_local_file(path)
            image.file = image.path = image.url = path
        return True

    try:
        if await asyncio.wait_for(recover_all(), timeout=8):
            event.set_extra("lifebuddy_reply_recovered", True)
            return
        logger.warning("QQ 引用图恢复失败：缓存和 get_image 均未返回有效图片")
    except Exception as exc:
        # OneBot 异常可能带完整的临时图片链接。
        logger.warning("QQ 引用图恢复失败：%s", type(exc).__name__)
    stop_event(event)
    await event.send(event.plain_result("引用的图片没能下载，请把原图重新发一下再 @ 我。"))

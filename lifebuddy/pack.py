from __future__ import annotations

import re

from astrbot.api.event import AstrMessageEvent

from .identity import is_admin, is_private_chat, is_public_group
from .store import BuddyStore, Pack

NEXT_PACKS = 4
_LEVEL = re.compile(r"\d{1,2}(?:\.\d)?\+?")

USAGE = (
    "排包\n"
    "/rb pack  接下来 4 个包\n"
    "/rb pack <序号>  看曲目\n"
    "/rb pack add <包名>  管理员，加在队尾\n"
    "/rb pack name <序号> <包名>  管理员改名\n"
    "/rb pack del <序号>  管理员删除\n"
    "/rb pack done <序号>  管理员，这个包发出去了\n"
    "/rb pack up <序号>  /rb pack down <序号>  管理员调顺序\n"
    "/rb pack song <序号> <等级> <做谱人> <曲名>\n"
    "  曲名可以有空格，做谱人是一个词\n"
    "/rb pack song del <序号> <曲号>\n"
    "序号是当前队列顺序"
)

_ADD = frozenset({"add", "加"})
_NAME = frozenset({"name", "改名"})
_DEL = frozenset({"del", "删", "delete"})
_DONE = frozenset({"done", "发出", "发了"})
_SONG = frozenset({"song", "曲"})
_ALL = frozenset({"all", "全部"})
_UP = frozenset({"up", "上"})
_DOWN = frozenset({"down", "下"})


def _closed(event: AstrMessageEvent, runtime) -> str | None:
    if is_public_group(event, runtime.settings):
        return "排包只在组内群看"
    if is_private_chat(event) and not is_admin(event, runtime.context):
        return "排包在组内群看"
    return None


def _summary(packs: list[Pack], *, limit: int | None) -> str:
    if not packs:
        return "还没有排包"
    shown = packs if limit is None else packs[:limit]
    title = f"排包 {len(packs)} 个" if limit is None else f"接下来 {len(shown)} 个包"
    lines = [title]
    for i, pack in enumerate(shown, 1):
        lines.append(f"{i}. {pack.name}  {len(pack.songs)}首")
    lines.append("/rb pack <序号> 看曲目")
    return "\n".join(lines)


def _detail(index: int, pack: Pack) -> str:
    lines = [f"{index}. {pack.name}"]
    if not pack.songs:
        lines.append("还没有曲")
        return "\n".join(lines)
    for i, song in enumerate(pack.songs, 1):
        lines.append(f"{i}. {song.title}  {song.level}  {song.charter}")
    return "\n".join(lines)


def _index(token: str, count: int) -> int | None:
    if not token.isdigit():
        return None
    number = int(token)
    if 1 <= number <= count:
        return number
    return None


async def handle_pack(event: AstrMessageEvent, runtime, args: list[str]):
    closed = _closed(event, runtime)
    if closed:
        yield event.plain_result(closed)
        return

    store: BuddyStore = runtime.store
    admin = is_admin(event, runtime.context)
    packs = store.list_packs()
    if not args or args[0].lower() in ("list", "ls"):
        yield event.plain_result(_summary(packs, limit=NEXT_PACKS))
        return
    head = args[0].lower()
    if head in ("help", "?"):
        yield event.plain_result(USAGE)
        return
    if head in _ALL:
        if not admin:
            yield event.plain_result("只有管理员能看全部")
            return
        yield event.plain_result(_summary(packs, limit=None))
        return

    if head in _ADD | _NAME | _DEL | _DONE | _SONG | _UP | _DOWN:
        if not admin:
            yield event.plain_result("只有管理员能改排包")
            return
        async for result in _edit(event, store, head, args[1:], packs):
            yield result
        return

    number = _index(head, len(packs))
    if number is None:
        yield event.plain_result("序号对不上。先 /rb pack 看接下来的包" if packs else "还没有排包")
        return
    if not admin and number > NEXT_PACKS:
        yield event.plain_result(f"只能看接下来 {NEXT_PACKS} 个。/rb pack")
        return
    yield event.plain_result(_detail(number, packs[number - 1]))


async def _edit(event: AstrMessageEvent, store: BuddyStore, head: str, rest: list[str], packs: list[Pack]):
    if head in _ADD:
        name = " ".join(rest).strip()
        if not name:
            yield event.plain_result("用法：/rb pack add <包名>")
            return
        pack = store.add_pack(name)
        index = len(store.list_packs())
        yield event.plain_result(f"已加 {index}. {pack.name}")
        return

    if head in _UP or head in _DOWN:
        if len(rest) != 1:
            yield event.plain_result("用法：/rb pack up <序号>")
            return
        number = _index(rest[0], len(packs))
        if number is None:
            yield event.plain_result("序号对不上。先 /rb pack 看接下来的包")
            return
        delta = -1 if head in _UP else 1
        if not 1 <= number + delta <= len(packs):
            yield event.plain_result("已经在最前" if delta < 0 else "已经在最后")
            return
        moved = store.move_pack(number, delta)
        if moved is None:
            yield event.plain_result("序号对不上。先 /rb pack 看接下来的包")
            return
        yield event.plain_result(f"已挪到 {number + delta}. {moved.name}")
        return

    if head in _SONG:
        async for result in _song(event, store, rest, packs):
            yield result
        return

    if len(rest) < 1:
        yield event.plain_result(USAGE)
        return
    number = _index(rest[0], len(packs))
    if number is None:
        yield event.plain_result("序号对不上。先 /rb pack 看接下来的包")
        return
    pack = packs[number - 1]

    if head in _NAME:
        name = " ".join(rest[1:]).strip()
        if not name:
            yield event.plain_result("用法：/rb pack name <序号> <包名>")
            return
        renamed = store.rename_pack(number, name)
        yield event.plain_result(f"已改名 {number}. {renamed.name if renamed else name}")
        return
    if head in _DEL:
        store.delete_pack(number)
        yield event.plain_result(f"已删 {number}. {pack.name}")
        return
    if head in _DONE:
        store.finish_pack(number)
        yield event.plain_result(f"已发 {number}. {pack.name}")
        return
    yield event.plain_result(USAGE)


async def _song(event: AstrMessageEvent, store: BuddyStore, rest: list[str], packs: list[Pack]):
    if rest and rest[0].lower() in _DEL:
        if len(rest) != 3:
            yield event.plain_result("用法：/rb pack song del <序号> <曲号>")
            return
        number = _index(rest[1], len(packs))
        if number is None or not rest[2].isdigit():
            yield event.plain_result("序号或曲号对不上。先 /rb pack <序号>")
            return
        song = store.delete_pack_song(number, int(rest[2]))
        if song is None:
            yield event.plain_result("序号或曲号对不上。先 /rb pack <序号>")
            return
        yield event.plain_result(f"已删曲 {song.title}")
        return

    if len(rest) < 4:
        yield event.plain_result("用法：/rb pack song <序号> <等级> <做谱人> <曲名>")
        return
    number = _index(rest[0], len(packs))
    if number is None:
        yield event.plain_result("序号对不上。先 /rb pack 看接下来的包")
        return
    level, charter = rest[1], rest[2]
    title = " ".join(rest[3:]).strip()
    if not _LEVEL.fullmatch(level):
        yield event.plain_result("等级写成 12 这种")
        return
    if not title:
        yield event.plain_result("曲名呢")
        return
    pack = store.add_pack_song(number, title, level, charter)
    if pack is None:
        yield event.plain_result("序号对不上。先 /rb pack 看接下来的包")
        return
    song = pack.songs[-1]
    yield event.plain_result(f"已加到 {number}. {pack.name}\n{len(pack.songs)}. {song.title}  {song.level}  {song.charter}")

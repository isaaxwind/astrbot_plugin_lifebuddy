from __future__ import annotations

import random
import re
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from astrbot.api.event import AstrMessageEvent

from .identity import group_key, is_directed_at_bot, is_private_chat, is_self_message, self_id, sender_qq, stop_event
from .store import BuddyStore, JijuQuote

TZ = ZoneInfo("Asia/Shanghai")
FUDU_ECHO_MIN = 4
FUDU_ECHO_CHANCES = (0.20, 0.60, 1.00)
FUDU_STAT_MIN = 3
JIJU_REPEAT_BLOCK = 3
JIJU_ECHO_CHANCE = 0.05
JIJU_CHAT_CHANCE = 0.0001
MAX_FUDU_LEN = 200

_SPECIAL = re.compile(r"[^\w\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef]")
_COMMAND = re.compile(r"^[/／!！.]")
_URL = re.compile(
    r"(https?://|www\.|"
    r"[a-z0-9][a-z0-9.-]*\.(com|net|org|cn|cc|io|tv|me|xyz|top|app|co|info|gov|edu)"
    r"(/|\b))",
    re.I,
)

USAGE_FUDU = (
    "/复读  本周最长复读链\n"
    "/复读 周|月|总\n"
    "/复读 链  最近复读链\n"
    "/复读 链 <编号>  看内容和参与者"
)
USAGE_JIJU = (
    "/金句  昨日金句\n"
    "/金句 7  近7天\n"
    "/金句 总  历史最长的5句"
)

_listed_chains: dict[str, list[int]] = {}


def now_dt() -> datetime:
    return datetime.now(TZ)


def today_str(when: datetime | None = None) -> str:
    return (when or now_dt()).date().isoformat()


def period_start(kind: str) -> int:
    now = now_dt()
    if kind == "month":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    elif kind == "all":
        return 0
    else:
        monday = now.date() - timedelta(days=now.weekday())
        start = datetime.combine(monday, datetime.min.time(), TZ)
    return int(start.timestamp())


def _clip(text: str, limit: int = 40) -> str:
    raw = (text or "").replace("\n", " ").strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1] + "…"


_CMD_HEADS = {
    "help", "帮助", "ask", "rb", "rbdx", "recommend", "pack", "top", "bottom",
    "nick", "dib", "advice", "fight",
    "复读", "fudu", "金句", "jiju", "city", "weather", "城市", "天气",
    "sleep", "睡觉",
    "左对称", "右对称", "上对称", "下对称", "倒放",
    "对称", "对称左", "对称右", "对称上", "对称下",
}


def is_command_text(text: str) -> bool:
    raw = (text or "").lstrip()
    if _COMMAND.match(raw):
        return True
    if raw.startswith("来首") and len(raw) >= 2:
        return True
    if raw.endswith("是什么歌") and len(raw) >= 4:
        return True
    head = raw.split()[0] if raw else ""
    if head in _CMD_HEADS:
        return True
    return False


def is_jiju_text(text: str) -> bool:
    raw = (text or "").strip()
    if not raw or is_command_text(raw):
        return False
    if _URL.search(raw):
        return False
    if _SPECIAL.search(raw):
        return False
    return True


def _people_line(store: BuddyStore, qqs: list[str]) -> str:
    names = [store.display_name(qq) for qq in qqs]
    return "、".join(names) if names else "（无人）"


async def handle_fudu(event: AstrMessageEvent, store: BuddyStore):
    if is_private_chat(event):
        yield event.plain_result("复读统计只记群里的")
        return
    gid = group_key(event)
    parts = event.message_str.split()
    args = parts[1:] if parts else []
    token = args[0].lower() if args else ""
    if token in ("help", "?", "帮助"):
        yield event.plain_result(USAGE_FUDU)
        return
    if token in ("链", "chain", "chains"):
        async for result in _fudu_chains(event, store, gid, args[1:]):
            yield result
        return
    kind = "week"
    if token in ("周", "week", "weekly"):
        kind = "week"
    elif token in ("月", "month", "monthly"):
        kind = "month"
    elif token in ("总", "all", "总榜"):
        kind = "all"
    elif token:
        yield event.plain_result(USAGE_FUDU)
        return
    title = {"week": "本周", "month": "本月", "all": "总"}[kind]
    chain = store.longest_fudu_chain(gid, period_start(kind))
    if not chain:
        yield event.plain_result(f"{title}还没有够格的复读链")
        return
    yield event.plain_result(_chain_text(store, chain, f"{title}最长复读"))


async def _fudu_chains(event: AstrMessageEvent, store: BuddyStore, gid: str, rest: list[str]):
    if rest and rest[0].isdigit():
        listed = _listed_chains.get(gid) or []
        idx = int(rest[0])
        chain_id = listed[idx - 1] if 1 <= idx <= len(listed) else idx
        chain = store.get_fudu_chain(gid, chain_id)
        if not chain:
            yield event.plain_result("没有这条复读链")
            return
        yield event.plain_result(_chain_text(store, chain, f"复读 {chain['length']} 人"))
        return
    items = store.list_fudu_chains(gid)
    if not items:
        yield event.plain_result("还没有够格的复读链")
        return
    _listed_chains[gid] = [item["id"] for item in items]
    lines = ["最近复读链"]
    for i, item in enumerate(items, 1):
        lines.append(f"{i}. {item['length']}人  {_clip(item['text'])}")
    yield event.plain_result("\n".join(lines))


async def handle_jiju(event: AstrMessageEvent, store: BuddyStore):
    if is_private_chat(event):
        yield event.plain_result("金句只记群里的")
        return
    gid = group_key(event)
    parts = event.message_str.split()
    args = parts[1:] if parts else []
    token = args[0].lower() if args else ""
    if token in ("help", "?", "帮助"):
        yield event.plain_result(USAGE_JIJU)
        return
    if token in ("总", "历史", "all", "最长"):
        quotes = store.longest_jiju(gid)
        if not quotes:
            yield event.plain_result("还没有金句")
            return
        yield event.plain_result(_jiju_list_text(store, "历史最长金句", quotes))
        return
    if token in ("7", "周"):
        until = today_str()
        since = (now_dt().date() - timedelta(days=6)).isoformat()
        quotes = store.recent_jiju(gid, since, until)
        if not quotes:
            yield event.plain_result("近7天还没有金句")
            return
        yield event.plain_result(_jiju_list_text(store, "近7天金句", quotes))
        return
    yesterday = (now_dt().date() - timedelta(days=1)).isoformat()
    store.finalize_jiju(gid, yesterday)
    quotes = store.list_jiju(gid, yesterday)
    if not quotes:
        yield event.plain_result("昨日没有金句")
        return
    yield event.plain_result(_jiju_announce_text(store, yesterday, quotes))


def _jiju_line(store: BuddyStore, index: int, quote: JijuQuote) -> str:
    author = f" by @{store.display_name(quote.qq)}" if quote.qq else ""
    return f"{index}、{quote.text} （{quote.day}{author}）"


def _jiju_list_text(store: BuddyStore, title: str, quotes: list[JijuQuote]) -> str:
    lines = [title]
    for i, quote in enumerate(quotes, 1):
        lines.append(_jiju_line(store, i, quote))
    return "\n".join(lines)


def _jiju_announce_text(store: BuddyStore, day: str, quotes: list[JijuQuote]) -> str:
    if not quotes:
        return f"{day} 没有金句"
    return _jiju_list_text(store, f"{day} 金句", quotes)


def _chain_text(store: BuddyStore, chain: dict, title: str) -> str:
    return "\n".join(
        [
            f"{title}：{chain['length']} 人",
            f"「{chain['text']}」",
            _people_line(store, chain["people"]),
        ]
    )


def _pick_recent_jiju(store: BuddyStore, gid: str) -> str:
    until = today_str()
    since = (now_dt().date() - timedelta(days=6)).isoformat()
    quotes = store.recent_jiju(gid, since, until)
    if not quotes:
        return ""
    return random.choice(quotes).text


async def process_group_chat(event: AstrMessageEvent, store: BuddyStore, context=None):
    if is_private_chat(event) or is_self_message(event):
        return
    gid = group_key(event)
    if not gid or gid == "private":
        return
    text = (event.message_str or "").strip()
    qq = sender_qq(event)
    if not qq:
        return

    async for result in _maybe_announce_jiju(event, store, gid):
        yield result

    if not text or is_command_text(text):
        return

    echoed = False
    async for result in _handle_fudu_message(event, store, gid, qq, text):
        yield result
        checker = getattr(event, "is_stopped", None)
        if callable(checker) and checker():
            echoed = True
    if echoed:
        return

    state = store.fudu_state(gid)
    repeating = bool(
        state and text == state.get("text") and len(state.get("people") or []) >= JIJU_REPEAT_BLOCK
    )
    talking_to_bot = is_directed_at_bot(event, context)
    if is_jiju_text(text) and not repeating and not talking_to_bot:
        store.add_jiju_candidate(gid, today_str(), text, qq)

    if state and len(state.get("people") or []) > 1:
        return
    if random.random() < JIJU_CHAT_CHANCE:
        quote = _pick_recent_jiju(store, gid)
        if quote:
            stop_event(event)
            yield event.plain_result(quote)


async def _maybe_announce_jiju(event: AstrMessageEvent, store: BuddyStore, gid: str):
    today = today_str()
    yesterday = (now_dt().date() - timedelta(days=1)).isoformat()
    last = store.jiju_announced_day(gid)
    if last == today:
        return
    quotes = store.finalize_jiju(gid, yesterday)
    store.mark_jiju_announced(gid, today)
    if quotes:
        yield event.plain_result(_jiju_announce_text(store, yesterday, quotes))


async def _handle_fudu_message(
    event: AstrMessageEvent,
    store: BuddyStore,
    gid: str,
    qq: str,
    text: str,
):
    now = int(time.time())
    bot = self_id(event)
    if bot and qq == bot:
        return
    state = store.fudu_state(gid)
    ended: dict | None = None

    if state and text == state["text"]:
        people = list(state["people"])
        if qq in people:
            return
        if len(text) > MAX_FUDU_LEN:
            ended = state
            store.clear_fudu_state(gid)
        else:
            people.append(qq)
            store.set_fudu_state(
                gid,
                text,
                people,
                bot_echoed=state["bot_echoed"],
                started_at=state["started_at"],
            )
            if len(people) >= JIJU_REPEAT_BLOCK:
                store.block_jiju_text(gid, today_str(), text)
            async for result in _maybe_echo(event, store, gid, text, people, state):
                yield result
            return
    else:
        if state:
            ended = state
        if 0 < len(text) <= MAX_FUDU_LEN:
            store.set_fudu_state(gid, text, [qq], bot_echoed=False, started_at=now)
        else:
            store.clear_fudu_state(gid)

    if ended:
        async for result in _close_chain(event, store, gid, ended, now):
            yield result


async def _close_chain(event: AstrMessageEvent, store: BuddyStore, gid: str, state: dict, now: int):
    bot = self_id(event)
    people = [qq for qq in (state.get("people") or []) if qq and qq != bot]
    text = str(state.get("text") or "")
    if len(people) < FUDU_STAT_MIN:
        return
    _chain_id, _best, broken = store.save_fudu_chain(
        gid, text, people, int(state.get("started_at") or now), now
    )
    if broken:
        yield event.plain_result(
            f"复读新纪录！{len(people)} 人\n「{_clip(text, 60)}」"
        )


async def _maybe_echo(
    event: AstrMessageEvent,
    store: BuddyStore,
    gid: str,
    text: str,
    people: list[str],
    prev: dict,
):
    if prev.get("bot_echoed"):
        return
    n = len(people)
    if n < FUDU_ECHO_MIN:
        return
    step = min(n - FUDU_ECHO_MIN, len(FUDU_ECHO_CHANCES) - 1)
    chance = FUDU_ECHO_CHANCES[step]
    if random.random() >= chance:
        return
    echoed = text
    if random.random() < JIJU_ECHO_CHANCE:
        quote = _pick_recent_jiju(store, gid)
        if quote:
            echoed = quote
    store.set_fudu_state(
        gid,
        text,
        people,
        bot_echoed=True,
        started_at=int(prev.get("started_at") or time.time()),
    )
    stop_event(event)
    yield event.plain_result(echoed)

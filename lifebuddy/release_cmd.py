from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from statistics import mean

from astrbot.api.event import AstrMessageEvent

from .chart_stats import (
    DIFF_LABELS, DIFF_SP, EMPTY_CHART_NOTES, SP_JSON_ENTRY_DIFF, ChartStatRow,
    _level_text, _sp_level_text, ensure_song_stats,
)
from .identity import mentioned_qqs, self_id, sender_qq
from .rbdx import (
    RbdxAPI, format_level_label, parse_level_spec, song_charter, song_sp_level, special_ext_id,
)
from .store import BuddyStore

LIMIT = 30
USAGE = "用法：/release [@成员或QQ号或谱师别名] [等级或档位]，例如 /release 12.10"


def _target(event: AstrMessageEvent, store: BuddyStore) -> tuple[str, int | str | None]:
    parts = event.message_str.split(maxsplit=1)
    text = parts[1].strip() if len(parts) == 2 else ""
    targets = [qq for qq in mentioned_qqs(event) if qq != self_id(event)]
    if len(targets) > 1:
        raise ValueError("一次只能查一位成员")
    qq = sender_qq(event)
    if targets:
        qq = targets[0]
        # AstrBot 的 OneBot 适配器会把 At 渲染为 @群名片(QQ)，群名片可含空格。
        text = re.sub(rf"^@.*?\({re.escape(qq)}\)", "", text).strip()
        text = re.sub(r"^@\S+\s*", "", text).strip()
    else:
        args = text.split()
        if args and re.fullmatch(r"@?[1-9]\d{4,11}", args[0]):
            qq = args.pop(0).lstrip("@")
        elif args and parse_level_spec(args[0]) is None:
            name = args.pop(0).casefold()
            matches = {q for q, alias in store.list_charter_aliases() if alias.casefold() == name}
            if len(matches) > 1:
                raise ValueError("这个别名对应多人，请 @ 成员或写 QQ 号")
            if not matches:
                raise ValueError(USAGE)
            qq = matches.pop()
        text = " ".join(args)
    if not qq:
        raise ValueError("拿不到 QQ 号")
    if not text:
        return qq, None
    level = parse_level_spec(text)
    if level is None:
        raise ValueError(USAGE)
    return qq, level


# 曲库同时使用「甲(B/H) 乙(M)」「B/M：甲 H：乙」「甲（M：乙）」。
_PUNCTUATION = str.maketrans("（）：", "():")
_COLORS = r"(?:SP|[BMH])(?:/(?:SP|[BMH]))*"
_NAME = r"[^()、,，/＆&\s]+&?"
_SUFFIX = re.compile(rf"({_NAME})\(({_COLORS})\)", re.I)
_PREFIX = re.compile(rf"({_COLORS}):\s*({_NAME})", re.I)
_JOINT = re.compile(r"[、/,，＆+]|&(?=\s*\S)|\s*feat\.\s*|VS", re.I)


def _credits(credit: str, *, special: bool = False) -> dict[str, str]:
    """Resolve marked assignments. Never guess an ordering for multiple names."""
    text = credit.translate(_PUNCTUATION)
    assigned = {
        color.upper(): name
        for name, colors in _SUFFIX.findall(text)
        for color in colors.split("/")
    }
    for colors, name in _PREFIX.findall(text):
        for color in colors.split("/"):
            assigned[color.upper()] = name
    # 七姑（M：冷妈）中的七姑负责其余主谱。未标难度的联名不分摊。
    default = _PREFIX.sub("", _SUFFIX.sub("", text)).replace("()", "").strip(" 、,，/")
    if default and not _JOINT.search(default):
        for color in (("SP",) if special else DIFF_LABELS[:DIFF_SP]):
            assigned.setdefault(color, default)
    return assigned


def _matches(author: str, names: set[str]) -> bool:
    # 保留 Pumpking（多多）等单人别名，不对姓名做子串匹配。
    text = author.translate(_PUNCTUATION).casefold()
    return bool(text) and (text in names or any(
        part.strip() in names for part in re.split(r"[()]", text)
    ))


def _difficulty_meta(song: dict, diff: int) -> dict:
    for item in song.get("difficulties") or []:
        if isinstance(item, dict) and str(item.get("difficulty")) == str(diff):
            return item
    return {}


def _main_charts(song: dict, names: set[str]) -> list[ChartStatRow]:
    credits = _credits(song_charter(song))
    levels = list(song.get("level") or [])
    rows = []
    for diff, color in enumerate(DIFF_LABELS[:DIFF_SP]):
        author = song_charter(_difficulty_meta(song, diff)) or credits.get(color, "")
        if not _matches(author, names):
            continue
        try:
            level = int(levels[diff])
        except (IndexError, ValueError, TypeError):
            continue
        if level <= 0:
            continue
        label = _level_text(song, diff, level) if level >= 12 else str(level)
        rows.append(ChartStatRow(
            song_id=int(song["id"]), name=song.get("name") or str(song["id"]),
            charter=author, diff=diff, level=level, level_text=label, notes=0, end_ms=0,
        ))
    return rows


def _in_scope(level: int, label: str, query: int | str | None) -> bool:
    return query is None or query == level or query == label


def _special_info(song: dict, meta: dict) -> tuple[str, int | None, str]:
    """SP 的等级优先读关联信息，署名只取独立谱包或 SP 自己的字段。"""
    special = song["special"] if isinstance(song.get("special"), dict) else {}
    detail = _difficulty_meta(meta, DIFF_SP)
    author = (
        song_charter(detail) or song_charter(meta) or song_charter(special)
        or str(special.get("ExtCharter") or "").strip()
    )
    level = song_sp_level(song)
    if level:
        return author, level, _sp_level_text(song, level)
    # 仅提供 hasSpecial / specialID 时，按独立包的 SP 记录补齐等级。
    source = detail or meta
    raw_level = source.get("level")
    if isinstance(raw_level, (list, tuple)):
        raw_level = raw_level[0] if raw_level else None
    try:
        level = int(raw_level)
    except (TypeError, ValueError):
        return author, None, ""
    if level <= 0:
        return author, None, ""
    labels = source.get("levelLabels")
    label = source.get("levelLabel")
    if not label and isinstance(labels, (list, tuple)) and labels:
        label = labels[0]
    subdiff = source.get("subdiff")
    if isinstance(subdiff, (list, tuple)):
        subdiff = subdiff[0] if subdiff else 0
    try:
        tier = int(subdiff or 0)
    except (TypeError, ValueError):
        tier = 0
    return author, level, str(label or format_level_label(level, tier))


async def _special_chart(
    rbdx: RbdxAPI, song: dict, names: set[str], query: int | str | None,
) -> tuple[ChartStatRow | None, bool]:
    """返回匹配的 SP 和是否缺失元数据。不能用主谱署名预筛 SP。"""
    ext = special_ext_id(song)
    if not ext:
        return None, False
    special = song["special"] if isinstance(song.get("special"), dict) else {}
    author, level, label = _special_info(song, special.get("linkedSong") or {})
    if level and not _in_scope(level, label, query):
        return None, False
    if not author or not level:
        try:
            meta = await asyncio.wait_for(rbdx.fetch_special_meta(ext), timeout=15)
        except (TimeoutError, OSError, RuntimeError, ValueError):
            return None, True
        author, level, label = _special_info(song, meta or {})
    if not author or not level:
        return None, True
    if not _in_scope(level, label, query):
        return None, False
    # 独立包中只有 SP 可计入，不能把它的占位 B/M/H 当作三张主谱。
    credit = _credits(author, special=True).get("SP", "")
    if not _matches(credit, names):
        return None, False
    return ChartStatRow(
        song_id=int(song["id"]), name=song.get("name") or str(song["id"]),
        charter=credit, diff=DIFF_SP, level=level, level_text=label, notes=0, end_ms=0,
    ), False


def _tier(row: ChartStatRow) -> int | None:
    # 12.10 是第十档，14.0 是第零档，不能用浮点数或字符串排序。
    suffix = row.level_text.partition(".")[2]
    return int(suffix) if suffix.isdecimal() else None


def _rank_key(row: ChartStatRow) -> tuple:
    tier = _tier(row)
    # 未标档位的放最后；同档内缺物量的放最后。
    return (tier is None, tier, not row.notes, row.notes, row.song_id, row.diff)


def _average_label(rows: list[ChartStatRow]) -> str:
    level = rows[0].level
    tiers = [tier for row in rows if (tier := _tier(row)) is not None]
    if not tiers:
        return str(level)
    avg = mean(tiers)
    label = f"{level}.{int(avg + 0.5)}"
    if avg % 1:
        label = f"{level} 级（平均 {avg:.2f} 档，约 {label}）"
    if len(tiers) != len(rows):
        label += f"（有档位 {len(tiers)} 张）"
    return label


async def _details(
    store: BuddyStore, rbdx: RbdxAPI, songs: dict, rows: list[ChartStatRow], title: str
) -> str | None:
    # 物量缓存也以实际包 ID 和 JSON 难度为键。SP 换绑后不复用旧包物量。
    needed: dict[int, set[int]] = {}
    sources = {}
    for row in rows:
        sid, diff = row.song_id, row.diff
        if diff == DIFF_SP:
            sid, diff = special_ext_id(songs[sid]), SP_JSON_ENTRY_DIFF
        sources[row.song_id, row.diff] = sid, diff
        needed.setdefault(sid, set()).add(diff)
    await ensure_song_stats(store, rbdx, [{"id": sid} for sid in needed], needed)

    ranked = []
    for row in rows:
        sid, diff = sources[row.song_id, row.diff]
        tip = store.get_chart_note_stats(sid).get(diff)
        if tip and tip[0] <= EMPTY_CHART_NOTES:
            continue
        if tip and tip[1] > 0:
            row = replace(row, notes=tip[0], end_ms=tip[1])
        ranked.append(row)
    if not ranked:
        return None
    ranked.sort(key=_rank_key)
    lines = [f"{title} · {len(ranked)} 张"]
    for i, row in enumerate(ranked, 1):
        artist = songs[row.song_id].get("artist") or "未知艺术家"
        stats = f"{row.notes} notes · {row.density:.2f}/s" if row.notes else "物量暂缺"
        lines.append(f"{i}. {row.name} — {artist}  {row.diff_label}{row.level_text} · {stats}")
    known = [r for r in ranked if r.notes]
    lines.append(f"平均等级 {_average_label(ranked)}")
    if known:
        lines.append(f"平均 note 数 {mean(r.notes for r in known):.2f} · "
                     f"平均密度 {mean(r.density for r in known):.2f}/s")
    if len(known) != len(ranked):
        lines.append(f"物量和密度仅统计已读取的 {len(known)}/{len(ranked)} 张")
    return "\n".join(lines)


async def handle_release(event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI):
    try:
        qq, level = _target(event, store)
    except ValueError as exc:
        yield event.plain_result(str(exc))
        return
    # charter_names 依次返回登记称呼、群名片、谱师别名。
    candidates = [name.strip() for name in store.charter_names(qq) if name.strip()]
    display = next((name for name in candidates if name != qq), qq)
    names = {name.translate(_PUNCTUATION).casefold() for name in candidates}
    if not names:
        yield event.plain_result(f"{display} 还没有对应的谱师名，请管理员用 /nick alias add 登记")
        return
    try:
        catalog = await rbdx.fetch_catalog("custom")
    except Exception:
        catalog = []
    if not catalog:
        yield event.plain_result(f"{display}的已发布谱面暂时查不到，曲库连接失败")
        return
    # 有重复 ID 时保留带 SP 信息的记录。
    songs = {}
    for song in catalog:
        try:
            sid = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if sid > 0 and (sid not in songs or special_ext_id(song)):
            songs[sid] = song
    title = f"{display}的已发布"
    scope = f"{level}级谱" if level is not None else "谱面"
    matches: dict[int, list[ChartStatRow]] = {}
    for sid, song in songs.items():
        charts = [r for r in _main_charts(song, names) if _in_scope(r.level, r.level_text, level)]
        if charts:
            matches[sid] = charts

    def too_many() -> bool:
        return (len(matches) if level is None else sum(map(len, matches.values()))) > LIMIT

    if too_many():
        yield event.plain_result(f"{title}{scope}太多了！")
        return

    specials = await asyncio.gather(*(
        _special_chart(rbdx, song, names, level)
        for song in songs.values() if special_ext_id(song)
    ))
    for chart, _ in specials:
        if chart:
            matches.setdefault(chart.song_id, []).append(chart)
    if too_many():
        yield event.plain_result(f"{title}{scope}太多了！")
        return

    text = None
    if matches and level is None:
        overview = [f"{title} · {len(matches)} 首"]
        for sid in songs:
            if sid not in matches:
                continue
            charts = matches[sid]
            labels = " / ".join(f"{r.diff_label}{r.level_text}" for r in charts)
            artist = songs[sid].get("artist") or "未知艺术家"
            overview.append(f"{len(overview)}. {charts[0].name} — {artist}  {labels}")
        text = "\n".join(overview)
    elif matches:
        rows = [r for charts in matches.values() for r in charts]
        text = await _details(store, rbdx, songs, rows, f"{title} · {level} 级")
    missing = sum(unknown for _, unknown in specials)
    if not text:
        text = f"没有找到{title}{scope}"
        if level is None and not missing:
            text += "，可用 /nick alias add 对齐谱师名"
    if missing:
        text += f"\n曲库中有 {missing} 张 SP 暂未查到独立署名或等级，未计入。"
    yield event.plain_result(text)

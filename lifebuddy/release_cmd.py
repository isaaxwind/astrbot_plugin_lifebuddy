from __future__ import annotations

import re
from dataclasses import replace
from statistics import mean

from astrbot.api.event import AstrMessageEvent

from .chart_stats import (
    DIFF_LABELS, DIFF_SP, EMPTY_CHART_NOTES, SP_JSON_ENTRY_DIFF, ChartStatRow,
    _level_text, _sp_level_text, ensure_song_stats, note_json_url_for,
)
from .identity import mentioned_qqs, self_id, sender_qq
from .rbdx import RbdxAPI, parse_level_spec, song_charter, song_sp_level, special_ext_id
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
_SUFFIX = re.compile(rf"([^()、\s]+)\(({_COLORS})\)", re.I)
_PREFIX = re.compile(rf"({_COLORS}):\s*([^()\s、]+)", re.I)
_JOINT = re.compile(r"、|/|＆|&(?=\s*\S)|\s*feat\.\s*|VS", re.I)


def _credits(credit: str, names: set[str]) -> set[str]:
    if credit.casefold() in names:
        return set(DIFF_LABELS)
    text = credit.translate(_PUNCTUATION)
    assigned = {
        color.upper(): name
        for name, colors in _SUFFIX.findall(text)
        for color in colors.split("/")
    }
    for colors, name in _PREFIX.findall(text):
        for color in colors.split("/"):
            assigned[color.upper()] = name
    if assigned:
        default = _PREFIX.sub("", _SUFFIX.sub("", text)).strip(" ()、")
        return {
            color for color in DIFF_LABELS
            if assigned.get(color, default).casefold() in names
        }
    authors = _JOINT.split(text.replace("(", "、").replace(")", ""))
    if any(author.strip().casefold() in names for author in authors):
        return set(DIFF_LABELS)
    return set()


def _charts(song: dict, names: set[str]) -> list[ChartStatRow]:
    charter = song_charter(song)
    colors = _credits(charter, names)
    if not colors:
        return []
    levels = list(song.get("level") or [])
    rows = []
    for diff, color in enumerate(DIFF_LABELS):
        if color not in colors:
            continue
        if diff == DIFF_SP:
            level = song_sp_level(song)
            if not level:
                continue
            label = _sp_level_text(song, level) if level >= 12 else str(level)
        else:
            try:
                level = int(levels[diff])
            except (IndexError, ValueError, TypeError):
                continue
            if level <= 0:
                continue
            label = _level_text(song, diff, level) if level >= 12 else str(level)
        rows.append(ChartStatRow(
            song_id=int(song["id"]), name=song.get("name") or str(song["id"]),
            charter=charter, diff=diff, level=level, level_text=label, notes=0, end_ms=0,
        ))
    return rows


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
    needed: dict[int, set[int]] = {}
    overrides = {}
    for row in rows:
        sid = row.song_id
        if row.diff == DIFF_SP:
            ext = special_ext_id(songs[sid])
            if not ext:
                continue
            overrides[sid, DIFF_SP] = note_json_url_for(ext, SP_JSON_ENTRY_DIFF, rbdx)
        needed.setdefault(sid, set()).add(row.diff)
    await ensure_song_stats(
        store, rbdx, [songs[sid] for sid in needed], needed, url_overrides=overrides
    )

    ranked = []
    for row in rows:
        tip = store.get_chart_note_stats(row.song_id).get(row.diff)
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
    names = {name.casefold() for name in candidates}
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
    overview = []
    rows = []
    title = f"{display}的已发布"
    scope = f"{level}级谱" if level is not None else "谱面"
    for song in songs.values():
        charts = _charts(song, names)
        if not charts:
            continue
        if level is None:
            labels = " / ".join(f"{r.diff_label}{r.level_text}" for r in charts)
            artist = song.get("artist") or "未知艺术家"
            overview.append(f"{len(overview) + 1}. {charts[0].name} — {artist}  {labels}")
        else:
            rows.extend(r for r in charts if r.level == level or r.level_text == level)
        if len(overview) > LIMIT or len(rows) > LIMIT:
            yield event.plain_result(f"{title}{scope}太多了！")
            return
    text = None
    if overview:
        text = "\n".join([f"{title} · {len(overview)} 首", *overview])
    elif rows:
        text = await _details(store, rbdx, songs, rows, f"{title} · {level} 级")
    if not text:
        text = f"没有找到{title}{scope}"
        if level is None:
            text += "，可用 /nick alias add 对齐谱师名"
    yield event.plain_result(text)

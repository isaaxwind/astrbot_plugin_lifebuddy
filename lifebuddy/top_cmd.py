from __future__ import annotations

import asyncio

from astrbot.api.event import AstrMessageEvent

from .chart_stats import (
    ChartStatRow,
    CollectMeta,
    cache_coverage,
    catalog_needed_diffs,
    collect_level_stats,
    missing_chart_count,
)
from .rbdx import RbdxAPI
from .store import BuddyStore

TOP_N = 10
LENGTH_N = 20
USAGE = (
    "/top note [等级]  已发布谱物量最多的 10 首；不写等级=全曲\n"
    "/top density [等级]  物量密度（note/秒）最高的 10 首\n"
    "/top length [等级]  谱面时长最长的 20 首（按歌去重）\n"
    "/bottom note [等级]  物量最少的 10 首\n"
    "/bottom density [等级]  密度最低的 10 首\n"
    "/bottom length [等级]  谱面时长最短的 20 首（按歌去重）\n"
    "/top cache  看物量缓存进度\n"
    "等级按 B/M/H 整数级匹配，例如 13 含 13.0～13.x\n"
    "物量按单边 note 数；note 为 1 的空谱不列入结果\n"
    "重复查走缓存；缺缓存时会自动拉 note JSON"
)

_METRIC_ALIASES = {
    "note": "note",
    "notes": "note",
    "物量": "note",
    "density": "density",
    "dens": "density",
    "密度": "density",
    "length": "length",
    "len": "length",
    "时长": "length",
    "时间": "length",
}


def parse_rank_args(args: list[str]) -> tuple[str | None, int | None, str | None]:
    """Return (metric, level or None for all charts, error)."""
    if not args:
        return None, None, USAGE
    metric = _METRIC_ALIASES.get(args[0].strip().lower())
    if metric is None:
        return None, None, USAGE
    if len(args) == 1:
        return metric, None, None
    try:
        level = int(args[1])
    except ValueError:
        return None, None, "等级要写整数，例如 /top note 13；不写等级则查全曲"
    if level <= 0 or level > 20:
        return None, None, "等级不太对"
    return metric, level, None


def _metric_value(row: ChartStatRow, metric: str) -> float:
    if metric == "note":
        return float(row.notes)
    if metric == "length":
        return float(row.end_ms)
    return row.density


def _limit_for(metric: str) -> int:
    return LENGTH_N if metric == "length" else TOP_N


def _sort_key(row: ChartStatRow, metric: str, *, reverse: bool) -> tuple:
    value = _metric_value(row, metric)
    if reverse:
        return (-value, row.song_id, row.diff)
    return (value, row.song_id, row.diff)


def _format_duration(end_ms: int) -> str:
    total = max(0.0, end_ms / 1000.0)
    minutes = int(total // 60)
    seconds = total % 60
    if minutes:
        return f"{minutes}:{seconds:04.1f}"
    return f"{seconds:.1f}s"


def _format_row(index: int, row: ChartStatRow, metric: str) -> str:
    head = f"{index}. {row.name} ({row.diff_label}{row.level_text})"
    if metric == "note":
        return f"{head}  {row.notes}"
    if metric == "length":
        return f"{head}  {_format_duration(row.end_ms)}"
    return f"{head}  {row.density:.2f}/s  ({row.notes} notes / {row.end_ms / 1000:.1f}s)"


def _scope_label(level: int | None) -> str:
    return f"{level} 级" if level is not None else "全曲"


def _title(kind: str, metric: str, level: int | None) -> str:
    scope = _scope_label(level)
    limit = _limit_for(metric)
    if metric == "note":
        label, what_top, what_bottom = "note", "最多", "最少"
    elif metric == "length":
        label, what_top, what_bottom = "length", "最长", "最短"
    else:
        label, what_top, what_bottom = "density", "最高", "最低"
    if kind == "top":
        return f"{scope} {label} {what_top} Top {limit}"
    return f"{scope} {label} {what_bottom} Bottom {limit}"


def _rows_for_metric(rows: list[ChartStatRow], metric: str) -> list[ChartStatRow]:
    """Length ranks songs (one row each); note/density keep every chart."""
    if metric != "length":
        return rows
    best: dict[int, ChartStatRow] = {}
    for row in rows:
        prev = best.get(row.song_id)
        if prev is None or row.diff > prev.diff:
            best[row.song_id] = row
    return list(best.values())


def format_ranking(
    kind: str,
    metric: str,
    level: int | None,
    rows: list[ChartStatRow],
    meta: CollectMeta | None = None,
) -> str:
    reverse = kind == "top"
    scoped = _rows_for_metric(rows, metric)
    ordered = sorted(scoped, key=lambda row: _sort_key(row, metric, reverse=reverse))
    picked = ordered[: _limit_for(metric)]
    lines = [_title(kind, metric, level)]
    if not picked:
        if level is None:
            lines.append("暂时没有可读到物量的谱")
        else:
            lines.append("这个等级暂时没有可读到物量的谱")
        return "\n".join(lines)
    for index, row in enumerate(picked, start=1):
        lines.append(_format_row(index, row, metric))
    if meta is not None:
        if metric == "length":
            count_bit = f"统计 {len(scoped)} 首"
        else:
            count_bit = f"统计 {len(scoped)}/{meta.matched_charts} 张谱"
        lines.append(
            f"（{count_bit}；"
            f"本轮拉取 {meta.downloaded}，失败 {meta.failed}，缓存命中 {meta.from_cache}）"
        )
    return "\n".join(lines)


async def _safe_send(event: AstrMessageEvent, text: str) -> bool:
    """Send immediately outside the yield pipeline. Returns False if unavailable."""
    send = getattr(event, "send", None)
    if send is None:
        return False
    try:
        await send(event.plain_result(text))
        return True
    except Exception:
        return False


async def _reply(event: AstrMessageEvent, text: str):
    if not await _safe_send(event, text):
        yield event.plain_result(text)


async def _missing_fetch_count(
    store: BuddyStore, rbdx: RbdxAPI, level: int | None
) -> tuple[int, int, int]:
    """Return (missing_charts, ready_songs, total_songs)."""
    songs = await rbdx.fetch_catalog("custom")
    needed = catalog_needed_diffs(songs, level)
    ready, total, _missing_songs = cache_coverage(store, needed)
    return missing_chart_count(store, needed), ready, total


async def _handle_cache_status(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI
):
    try:
        songs = await rbdx.fetch_catalog("custom")
        needed = catalog_needed_diffs(songs, None)
        ready, total, missing = cache_coverage(store, needed)
        song_rows, chart_rows = store.chart_note_stats_counts()
    except Exception:
        async for item in _reply(event, "缓存状态读不到"):
            yield item
        return
    text = (
        f"物量缓存：歌曲 {ready}/{total} 已齐"
        f"（还缺 {missing}）\n"
        f"库里已有 {song_rows} 首歌、{chart_rows} 张谱面记录\n"
        f"缺的会在 /top /bottom /bm 查询时自动补"
    )
    async for item in _reply(event, text):
        yield item


async def _handle_rank(
    event: AstrMessageEvent,
    store: BuddyStore,
    rbdx: RbdxAPI,
    *,
    kind: str,
    args: list[str],
):
    metric, level, error = parse_rank_args(args)
    if error:
        yield event.plain_result(error)
        return
    assert metric is not None

    try:
        missing, _ready, total = await _missing_fetch_count(store, rbdx, level)
    except Exception:
        missing, total = -1, 0

    scope = _scope_label(level)
    if missing == 0 and total > 0:
        status = f"正在查询（{scope} {total} 首已缓存）"
    elif missing > 0:
        status = (
            f"正在查询：{scope}约 {total} 首，还需拉取 {missing} 张物量 JSON"
            f"（只读文件头，完成后会进缓存）"
        )
    else:
        status = "正在查询"

    if not await _safe_send(event, status):
        yield event.plain_result(status)

    last_progress = 0

    async def on_progress(done: int, total_n: int) -> None:
        nonlocal last_progress
        if done == last_progress:
            return
        last_progress = done
        await _safe_send(event, f"查询进度 {done}/{total_n}")

    try:
        rows, meta = await collect_level_stats(
            store, rbdx, level, progress=on_progress
        )
        text = format_ranking(kind, metric, level, rows, meta)
        if not await _safe_send(event, text):
            yield event.plain_result(text)
    except asyncio.CancelledError:
        await _safe_send(event, "查询被中断，已拉到的会留在缓存里，再打一次即可继续")
        raise
    except Exception:
        if not await _safe_send(event, "查询失败，稍后再试"):
            yield event.plain_result("查询失败，稍后再试")


async def handle_top(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI, args: list[str]
):
    if args and args[0].strip().lower() in {"cache", "缓存"}:
        async for result in _handle_cache_status(event, store, rbdx):
            yield result
        return
    if args and args[0].strip().lower() in {"warm", "预热"}:
        yield event.plain_result("已取消 /top warm；缺缓存时 /top /bottom /bm 会自动拉取")
        return
    async for result in _handle_rank(event, store, rbdx, kind="top", args=args):
        yield result


async def handle_bottom(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI, args: list[str]
):
    async for result in _handle_rank(event, store, rbdx, kind="bottom", args=args):
        yield result

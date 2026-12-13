from __future__ import annotations

import asyncio

from astrbot.api.event import AstrMessageEvent

from .chart_stats import ChartStatRow, CollectMeta, collect_level_stats, matching_level_charts
from .rbdx import RbdxAPI
from .store import BuddyStore

TOP_N = 10
USAGE = (
    "/top note <等级>  已发布谱该等级物量最多的 10 首\n"
    "/top density <等级>  物量密度（note/秒）最高的 10 首\n"
    "/bottom note <等级>  物量最少的 10 首\n"
    "/bottom density <等级>  密度最低的 10 首\n"
    "等级按 B/M/H 整数级匹配，例如 13 含 13.0～13.x\n"
    "物量按单边 note 数；首次查某等级会下谱包并缓存，之后秒出"
)

_METRIC_ALIASES = {
    "note": "note",
    "notes": "note",
    "物量": "note",
    "density": "density",
    "dens": "density",
    "密度": "density",
}


def parse_rank_args(args: list[str]) -> tuple[str | None, int | None, str | None]:
    """Return (metric, level, error)."""
    if not args:
        return None, None, USAGE
    metric = _METRIC_ALIASES.get(args[0].strip().lower())
    if metric is None:
        return None, None, USAGE
    if len(args) < 2:
        return None, None, USAGE
    try:
        level = int(args[1])
    except ValueError:
        return None, None, "等级要写整数，例如 /top note 13"
    if level <= 0 or level > 20:
        return None, None, "等级不太对"
    return metric, level, None


def _sort_key(row: ChartStatRow, metric: str, *, reverse: bool) -> tuple:
    value = row.notes if metric == "note" else row.density
    if reverse:
        return (-value, row.song_id, row.diff)
    return (value, row.song_id, row.diff)


def _format_row(index: int, row: ChartStatRow, metric: str) -> str:
    head = f"{index}. {row.name} ({row.diff_label}{row.level_text})"
    if metric == "note":
        return f"{head}  {row.notes}"
    return f"{head}  {row.density:.2f}/s  ({row.notes} notes / {row.end_ms / 1000:.1f}s)"


def _title(kind: str, metric: str, level: int) -> str:
    if kind == "top":
        what = "最多" if metric == "note" else "最高"
        label = "note" if metric == "note" else "density"
        return f"{level} 级 {label} {what} Top {TOP_N}"
    what = "最少" if metric == "note" else "最低"
    label = "note" if metric == "note" else "density"
    return f"{level} 级 {label} {what} Bottom {TOP_N}"


def format_ranking(
    kind: str,
    metric: str,
    level: int,
    rows: list[ChartStatRow],
    meta: CollectMeta | None = None,
) -> str:
    reverse = kind == "top"
    ordered = sorted(rows, key=lambda row: _sort_key(row, metric, reverse=reverse))
    picked = ordered[:TOP_N]
    lines = [_title(kind, metric, level)]
    if not picked:
        lines.append("这个等级暂时没有可读到物量的谱")
        return "\n".join(lines)
    for index, row in enumerate(picked, start=1):
        lines.append(_format_row(index, row, metric))
    if meta is not None:
        lines.append(
            f"（统计 {len(rows)}/{meta.matched_charts} 张谱；"
            f"本轮下载 {meta.downloaded}，失败 {meta.failed}，缓存命中 {meta.from_cache}）"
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


async def _missing_package_count(
    store: BuddyStore, rbdx: RbdxAPI, level: int
) -> tuple[int, int]:
    songs = await rbdx.fetch_catalog("custom")
    pairs = matching_level_charts(songs, level)
    needed: dict[int, set[int]] = {}
    for song, diff in pairs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        needed.setdefault(song_id, set()).add(diff)
    missing = 0
    for song_id, want in needed.items():
        cached = store.get_chart_note_stats(song_id)
        if not want.issubset(cached.keys()):
            missing += 1
    return missing, len(needed)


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
    assert metric is not None and level is not None

    try:
        missing, total = await _missing_package_count(store, rbdx, level)
    except Exception:
        missing, total = -1, 0

    if missing == 0 and total > 0:
        status = f"正在查询（{total} 首已缓存）"
    elif missing > 0:
        status = (
            f"正在查询：该等级约 {total} 首，还需下载 {missing} 个谱包"
            f"（首次较慢，会报进度；下完会缓存）"
        )
    else:
        status = "正在查询"

    # Prefer immediate send so the second reply isn't stuck behind a long generator.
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
        # Send the ranking immediately; a lone late yield can be dropped after a long wait.
        if not await _safe_send(event, text):
            yield event.plain_result(text)
    except asyncio.CancelledError:
        await _safe_send(event, "查询被中断，已下到的会留在缓存里，再打一次即可继续")
        raise
    except Exception:
        if not await _safe_send(event, "查询失败，稍后再试"):
            yield event.plain_result("查询失败，稍后再试")


async def handle_top(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI, args: list[str]
):
    async for result in _handle_rank(event, store, rbdx, kind="top", args=args):
        yield result


async def handle_bottom(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI, args: list[str]
):
    async for result in _handle_rank(event, store, rbdx, kind="bottom", args=args):
        yield result

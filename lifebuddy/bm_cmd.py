from __future__ import annotations

import asyncio

from astrbot.api.event import AstrMessageEvent

from .chart_stats import (
    ChartStatRow,
    CollectMeta,
    DIFF_SP,
    catalog_needed_for_color,
    collect_diff_stats,
    missing_chart_count,
)
from .rbdx import RbdxAPI
from .store import BuddyStore

USAGE = (
    "/bm <b|m|h|s> <note数> <时长秒>\n"
    "做完谱后按相近已发布谱推荐定级\n"
    "b/m/h/s = 绿/黄/红/蓝（SP）\n"
    "note 数按单边，与 /top 一致\n"
    "12+ 的 .x 是档位不是小数；推荐按档位平均\n"
    "旧≥10 显示档位：12.N↔10.N（13/14 合为旧11；13.8≡14.0→11.8）\n"
    "例如：/bm b 300 120"
)

# 12 级及以上每级档位数；.x 是档位。14 显示为 14.0～14.6。
_TIER_COUNT = {12: 10, 13: 8, 14: 7, 15: 8, 16: 3}

_DIFF_ALIASES = {
    "b": 0,
    "bas": 0,
    "basic": 0,
    "绿": 0,
    "绿谱": 0,
    "m": 1,
    "med": 1,
    "medium": 1,
    "黄": 1,
    "黄谱": 1,
    "h": 2,
    "har": 2,
    "hard": 2,
    "红": 2,
    "红谱": 2,
    "s": DIFF_SP,
    "sp": DIFF_SP,
    "special": DIFF_SP,
    "蓝": DIFF_SP,
    "蓝谱": DIFF_SP,
}

_COLOR_NAMES = {0: "绿谱", 1: "黄谱", 2: "红谱", DIFF_SP: "蓝谱"}
NEIGHBOR_N = 15
LIST_N = 10


def parse_bm_args(args: list[str]) -> tuple[int | None, int | None, float | None, str | None]:
    """Return (diff, notes, seconds, error)."""
    if len(args) < 3:
        return None, None, None, USAGE
    diff = _DIFF_ALIASES.get(args[0].strip().lower())
    if diff is None:
        return None, None, None, "难度写 b/m/h/s（绿/黄/红/蓝）"
    try:
        notes = int(args[1])
    except ValueError:
        return None, None, None, "note 数要写整数，例如 /bm b 300 120"
    if notes <= 1:
        return None, None, None, "note 数太小"
    try:
        seconds = float(args[2])
    except ValueError:
        return None, None, None, "时长要写秒数，例如 /bm b 300 120"
    if seconds <= 0:
        return None, None, None, "时长要大于 0"
    return diff, notes, seconds, None


def similarity_distance(
    row: ChartStatRow, *, target_notes: int, target_ms: int
) -> float:
    note_rel = abs(row.notes - target_notes) / max(target_notes, 1)
    time_rel = abs(row.end_ms - target_ms) / max(target_ms, 1)
    return note_rel + time_rel


def pick_neighbors(
    rows: list[ChartStatRow],
    *,
    target_notes: int,
    target_ms: int,
    limit: int = NEIGHBOR_N,
) -> list[tuple[float, ChartStatRow]]:
    scored = [
        (similarity_distance(row, target_notes=target_notes, target_ms=target_ms), row)
        for row in rows
    ]
    scored.sort(key=lambda item: (item[0], item[1].song_id))
    return scored[:limit]


def parse_level_tier(level: int, level_text: str) -> tuple[int, int]:
    """Return (major_level, 1-based tier). Untiered 12+ charts count as tier 1."""
    text = str(level_text or "").strip()
    major = int(level)
    tier_disp: int | None = None
    if text:
        if "." in text:
            head, tail = text.split(".", 1)
            try:
                major = int(head)
                tier_disp = int(tail)
            except ValueError:
                pass
        else:
            try:
                major = int(float(text))
            except ValueError:
                pass
    if major < 12:
        return major, 1
    count = _TIER_COUNT.get(major, 1)
    if tier_disp is None:
        return major, 1
    if major == 14:
        # Labels are 14.0～14.6 (7 tiers). Untiered already handled above.
        tier = tier_disp + 1
    else:
        tier = tier_disp
    return major, max(1, min(count, tier))


def to_new_score(level: int, level_text: str) -> float:
    """Continuous new-scale score; below 12 are integers, 12+ use tier slots."""
    major, tier = parse_level_tier(level, level_text)
    if major < 12:
        return float(major)
    count = _TIER_COUNT.get(major, 1)
    return major + (tier - 1) / count


def to_old_score(level: int, level_text: str) -> float:
    """Continuous old-scale score. 13+14 share old 11 across 14 tiers (13.8≡14.0)."""
    major, tier = parse_level_tier(level, level_text)
    if major < 3:
        return 1.0
    if major < 12:
        return float(major - 2)
    if major == 12:
        return 10.0 + (tier - 1) / 10.0
    if major == 13:
        # 13.1～13.8 → old 11.1～11.8
        return 11.0 + (tier - 1) / 14.0
    if major == 14:
        # 14.0 与 13.8 同档（11.8）；14.1～14.6 → 11.9～11.14
        return 11.0 + (6 + tier) / 14.0
    if major == 15:
        return 12.0 + (tier - 1) / 8.0
    if major == 16:
        return 13.0 + (tier - 1) / 3.0
    if major == 17:
        return 14.0
    return 15.0


def average_scores(
    neighbors: list[tuple[float, ChartStatRow]],
) -> tuple[float, float] | None:
    if not neighbors:
        return None
    new_total = 0.0
    old_total = 0.0
    for _dist, row in neighbors:
        new_total += to_new_score(row.level, row.level_text)
        old_total += to_old_score(row.level, row.level_text)
    n = len(neighbors)
    return new_total / n, old_total / n


def _score_to_tier(score: float, base: float, count: int) -> int:
    """Map continuous score in [base, base+1) back to 1-based tier."""
    raw = (score - base) * count + 1
    return max(1, min(count, int(round(raw))))


def format_new_level(new_score: float) -> str:
    """Below 12: decimal average. 12+: nearest tier label (incl. 12.10 / 14.0)."""
    if new_score < 12:
        return f"{new_score:.1f}"
    for major in (16, 15, 14, 13, 12):
        if new_score >= major:
            count = _TIER_COUNT[major]
            tier = _score_to_tier(new_score, float(major), count)
            if major == 14:
                return f"14.{tier - 1}"
            return f"{major}.{tier}"
    return f"{new_score:.1f}"


def format_old_level(old_score: float) -> str:
    """Below 10: decimal average. 10+: nearest old tier label (10.10 / 11.12 / 13.2)."""
    if old_score < 10:
        return f"{old_score:.1f}"
    for major, count in ((13, 3), (12, 8), (11, 14), (10, 10)):
        if old_score >= major:
            tier = _score_to_tier(old_score, float(major), count)
            return f"{major}.{tier}"
    if old_score < 15:
        return "14"
    return "15"


def old_label_from_new_label(new_label: str) -> str:
    """Old display from new display. 12.N↔10.N, 15.N↔12.N, 16.N↔13.N; only 13/14 share 11."""
    text = str(new_label or "").strip()
    if not text:
        return text
    if "." in text:
        head, tail = text.split(".", 1)
        try:
            major = int(head)
            tier_disp = int(tail)
        except ValueError:
            return text
    else:
        try:
            value = float(text)
        except ValueError:
            return text
        if value < 12:
            return f"{value - 2:.1f}"
        major = int(value)
        tier_disp = None

    if major < 12:
        try:
            return f"{float(text) - 2:.1f}"
        except ValueError:
            return text
    if major == 12:
        return f"10.{tier_disp}"
    if major == 13:
        return f"11.{tier_disp}"
    if major == 14:
        # 14.0→11.8 … 14.6→11.14（与 13.8 同档）
        return f"11.{8 + tier_disp}"
    if major == 15:
        return f"12.{tier_disp}"
    if major == 16:
        return f"13.{tier_disp}"
    if major == 17:
        return "14"
    return "15"


def format_level_pair(new_score: float, _old_score: float) -> str:
    # Derive old from new so 12.N↔10.N (only 13/14 share old 11); no independent old rounding.
    new_label = format_new_level(new_score)
    return f"{new_label}（新）{old_label_from_new_label(new_label)}（旧）"


def format_recommend(
    diff: int,
    notes: int,
    seconds: float,
    neighbors: list[tuple[float, ChartStatRow]],
    meta: CollectMeta | None = None,
) -> str:
    color = _COLOR_NAMES.get(diff, "?")
    lines = [f"{color}定级参考（{notes} notes / {seconds:g}s）"]
    if not neighbors:
        lines.append("附近没有可参考的已发布谱")
        return "\n".join(lines)
    scores = average_scores(neighbors)
    assert scores is not None
    avg_new, avg_old = scores
    lines.append(f"相近 {len(neighbors)} 张平均：{format_new_level(avg_new)}（新）")
    lines.append(f"推荐等级：{format_level_pair(avg_new, avg_old)}")
    lines.append("相近谱：")
    for index, (_dist, row) in enumerate(neighbors[:LIST_N], start=1):
        secs = row.end_ms / 1000.0
        lines.append(
            f"{index}. {row.name} ({row.diff_label}{row.level_text})"
            f"  {row.notes}n / {secs:.1f}s"
        )
    if len(neighbors) > LIST_N:
        lines.append(f"…另有 {len(neighbors) - LIST_N} 张参与平均")
    if meta is not None:
        lines.append(
            f"（样本池 {len(neighbors)}/{meta.matched_charts}；"
            f"本轮拉取 {meta.downloaded}，失败 {meta.failed}，缓存命中 {meta.from_cache}）"
        )
    return "\n".join(lines)


async def _safe_send(event: AstrMessageEvent, text: str) -> bool:
    send = getattr(event, "send", None)
    if send is None:
        return False
    try:
        await send(event.plain_result(text))
        return True
    except Exception:
        return False


async def handle_bm(
    event: AstrMessageEvent, store: BuddyStore, rbdx: RbdxAPI, args: list[str]
):
    diff, notes, seconds, error = parse_bm_args(args)
    if error:
        yield event.plain_result(error)
        return
    assert diff is not None and notes is not None and seconds is not None
    target_ms = int(round(seconds * 1000))

    try:
        songs = await rbdx.fetch_catalog("custom")
        needed, _selected = catalog_needed_for_color(songs, diff)
        missing = missing_chart_count(store, needed)
        total = len(needed)
    except Exception:
        missing, total = -1, 0

    color = _COLOR_NAMES.get(diff, "?")
    if missing == 0 and total > 0:
        status = f"正在定级（{color} {total} 首已缓存）"
    elif missing > 0:
        status = (
            f"正在定级：{color}约 {total} 首，还需拉取 {missing} 张物量 JSON"
            f"（只读文件头）"
        )
    else:
        status = "正在定级"

    if not await _safe_send(event, status):
        yield event.plain_result(status)

    last_progress = 0

    async def on_progress(done: int, total_n: int) -> None:
        nonlocal last_progress
        if done == last_progress:
            return
        last_progress = done
        await _safe_send(event, f"定级进度 {done}/{total_n}")

    try:
        rows, meta = await collect_diff_stats(
            store, rbdx, diff, progress=on_progress
        )
        neighbors = pick_neighbors(
            rows, target_notes=notes, target_ms=target_ms, limit=NEIGHBOR_N
        )
        text = format_recommend(diff, notes, seconds, neighbors, meta)
        if not await _safe_send(event, text):
            yield event.plain_result(text)
    except asyncio.CancelledError:
        await _safe_send(event, "定级被中断，已拉到的会留在缓存里，再打一次即可继续")
        raise
    except Exception:
        if not await _safe_send(event, "定级失败，稍后再试"):
            yield event.plain_result("定级失败，稍后再试")

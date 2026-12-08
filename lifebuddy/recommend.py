from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from astrbot.api.event import AstrMessageEvent

from .identity import group_key
from .rbdx import RbdxAPI, format_level_label, song_charter
from .settings import Settings

PACK_SIZE = 4
MAX_LEVEL = 14
HARD_INDEX = 2
_EXACT_TRIES = 80
_BACKTRACK_LIMIT = 20000

USAGE = (
    "/recommend  从内测谱 Hard 里随机 4 首，14 级及以下，做谱人不重复\n"
    "/recommend exact  一首 11、一首 12，再加两首 13 或 14\n"
    "/recommend all  算上英国人和韩国人\n"
    "/recommend all exact"
)


@dataclass(frozen=True)
class ChartOption:
    song_id: int
    name: str
    charter: str
    charter_key: str
    level: int
    level_text: str


def is_korean_charter(charter: str) -> bool:
    return "ixz&" in _charter_key(charter)


def _charter_key(charter: str) -> str:
    return (charter or "").replace("＆", "&").casefold().strip()


def _level_text(level: int, subdiff: int, label: str) -> str:
    if any(ch.isdigit() for ch in label):
        return label
    return format_level_label(level, subdiff)


def chart_options(song: dict[str, Any]) -> list[ChartOption]:
    try:
        song_id = int(song.get("id") or 0)
    except (TypeError, ValueError):
        return []
    name = str(song.get("name") or "").strip()
    charter = song_charter(song)
    if song_id <= 0 or not name or not charter:
        return []
    key = _charter_key(charter)
    if not key:
        return []

    levels = list(song.get("level") or [])
    subdiffs = list(song.get("subdiff") or [])
    labels = list(song.get("levelLabels") or [])
    if len(levels) <= HARD_INDEX:
        return []
    try:
        level = int(levels[HARD_INDEX])
    except (TypeError, ValueError):
        return []
    if level <= 0:
        return []
    try:
        subdiff = int(subdiffs[HARD_INDEX]) if len(subdiffs) > HARD_INDEX else 0
    except (TypeError, ValueError):
        subdiff = 0
    raw_label = labels[HARD_INDEX] if len(labels) > HARD_INDEX else ""
    label = str(raw_label).strip() if raw_label else ""
    return [ChartOption(song_id, name, charter, key, level, _level_text(level, subdiff, label))]


def eligible_charts(songs: list[dict[str, Any]], *, include_korean: bool) -> list[ChartOption]:
    charts: list[ChartOption] = []
    for song in songs:
        charter = song_charter(song)
        if not include_korean and is_korean_charter(charter):
            continue
        for chart in chart_options(song):
            if chart.level <= MAX_LEVEL:
                charts.append(chart)
    return charts


def pick_loose(charts: list[ChartOption], rng: random.Random) -> list[ChartOption] | None:
    by_charter: dict[str, list[ChartOption]] = {}
    for chart in charts:
        by_charter.setdefault(chart.charter_key, []).append(chart)
    keys = list(by_charter)
    rng.shuffle(keys)
    chosen: list[ChartOption] = []
    used_songs: set[int] = set()
    for key in keys:
        options = [chart for chart in by_charter[key] if chart.song_id not in used_songs]
        if not options:
            continue
        song_id = rng.choice(list({chart.song_id for chart in options}))
        chosen.append(rng.choice([chart for chart in options if chart.song_id == song_id]))
        used_songs.add(song_id)
        if len(chosen) == PACK_SIZE:
            return sorted(chosen, key=lambda chart: (chart.level, chart.name, chart.song_id))
    return None


def exact_shortage(charts: list[ChartOption]) -> str | None:
    missing = [str(level) for level in (11, 12) if not any(chart.level == level for chart in charts)]
    high = [chart for chart in charts if chart.level in (13, 14)]
    parts: list[str] = []
    if missing:
        parts.append(f"没有 {'、'.join(missing)} 级的谱")
    if len({chart.song_id for chart in high}) < 2 or len({chart.charter_key for chart in high}) < 2:
        parts.append("13 或 14 级凑不满两首")
    if not parts:
        return None
    return "，".join(parts)


def pick_exact(charts: list[ChartOption], rng: random.Random) -> list[ChartOption] | None:
    pool11 = [chart for chart in charts if chart.level == 11]
    pool12 = [chart for chart in charts if chart.level == 12]
    high = [chart for chart in charts if chart.level in (13, 14)]
    if not pool11 or not pool12 or len(high) < 2:
        return None
    pools = {"11": pool11, "12": pool12, "high": high}
    for _ in range(_EXACT_TRIES):
        picked = _exact_once(pools, rng)
        if picked:
            return picked
    return _exact_backtrack(pools, rng)


def _exact_sort(charts: list[ChartOption]) -> list[ChartOption]:
    return sorted(charts, key=lambda chart: (chart.level, chart.name, chart.song_id))


def _exact_once(
    pools: dict[str, list[ChartOption]], rng: random.Random
) -> list[ChartOption] | None:
    used_songs: set[int] = set()
    used_charters: set[str] = set()
    chosen: list[ChartOption] = []
    steps = ["11", "12", "high", "high"]
    rng.shuffle(steps)
    for step in steps:
        options = [
            chart
            for chart in pools[step]
            if chart.song_id not in used_songs and chart.charter_key not in used_charters
        ]
        if not options:
            return None
        chart = rng.choice(options)
        chosen.append(chart)
        used_songs.add(chart.song_id)
        used_charters.add(chart.charter_key)
    return _exact_sort(chosen)


def _exact_backtrack(pools: dict[str, list[ChartOption]], rng: random.Random) -> list[ChartOption] | None:
    shuffled = {name: items[:] for name, items in pools.items()}
    for items in shuffled.values():
        rng.shuffle(items)
    steps = sorted(("11", "12"), key=lambda name: len(shuffled[name])) + ["high", "high"]
    nodes = 0

    def walk(index: int, used_songs: set[int], used_charters: set[str]) -> list[ChartOption] | None:
        nonlocal nodes
        if index == len(steps):
            return []
        for chart in shuffled[steps[index]]:
            nodes += 1
            if nodes > _BACKTRACK_LIMIT:
                return None
            if chart.song_id in used_songs or chart.charter_key in used_charters:
                continue
            used_songs.add(chart.song_id)
            used_charters.add(chart.charter_key)
            rest = walk(index + 1, used_songs, used_charters)
            if rest is not None:
                return [chart, *rest]
            used_songs.remove(chart.song_id)
            used_charters.remove(chart.charter_key)
        return None

    found = walk(0, set(), set())
    if not found:
        return None
    return _exact_sort(found)


def format_pack(charts: list[ChartOption], *, include_all: bool, exact: bool) -> str:
    title = "散包"
    if exact:
        title += " exact"
    if include_all:
        title += "（含英国人、韩国人）"
    lines = [title]
    for index, chart in enumerate(charts, 1):
        lines.append(f"{index}. {chart.name}  {chart.level_text}  {chart.charter}")
    return "\n".join(lines)


def _parse_mode(args: list[str]) -> tuple[bool, bool] | None:
    tokens = [arg.lower() for arg in args]
    if any(token not in {"all", "exact"} for token in tokens):
        return None
    return "all" in tokens, "exact" in tokens


async def handle_recommend(event: AstrMessageEvent, rbdx: RbdxAPI, settings: Settings):
    parts = event.message_str.split()
    mode = _parse_mode(parts[1:] if parts else [])
    if mode is None:
        yield event.plain_result(USAGE)
        return
    include_all, exact = mode
    kind = "test_all" if include_all else "test"
    if not settings.allow_catalog(group_key(event), kind):
        yield event.plain_result("本群未开这类谱")
        return

    songs = await rbdx.fetch_catalog(kind)
    if not songs:
        yield event.plain_result("内测谱列表是空的")
        return
    charts = eligible_charts(songs, include_korean=include_all)
    rng = random.Random()
    if exact:
        shortage = exact_shortage(charts)
        if shortage:
            yield event.plain_result(shortage)
            return
        picked = pick_exact(charts, rng)
        if not picked:
            yield event.plain_result("凑不齐一首 11、一首 12、两首 13 或 14，做谱人不能重复")
            return
    else:
        picked = pick_loose(charts, rng)
        if not picked:
            yield event.plain_result("凑不齐 4 首 Hard（14 级及以下，做谱人不能重复）")
            return
    yield event.plain_result(format_pack(picked, include_all=include_all, exact=exact))

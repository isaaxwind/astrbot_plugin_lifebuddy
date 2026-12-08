from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any

from astrbot.api.event import AstrMessageEvent

from .identity import group_key
from .rbdx import RbdxAPI, format_level_label, song_charter, song_sp_level
from .settings import Settings

PACK_SIZE = 4
MAX_LEVEL = 14
EXACT_LEVELS = (11, 12, 13, 14)
_EXACT_TRIES = 80
_BACKTRACK_LIMIT = 20000

USAGE = (
    "/recommend  从内测谱里随机 4 首，14 级及以下，做谱人不重复\n"
    "/recommend exact  正好 11、12、13、14 各一首\n"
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
    found: list[ChartOption] = []
    for idx in range(3):
        try:
            level = int(levels[idx]) if idx < len(levels) else 0
        except (TypeError, ValueError):
            continue
        if level <= 0:
            continue
        try:
            subdiff = int(subdiffs[idx]) if idx < len(subdiffs) else 0
        except (TypeError, ValueError):
            subdiff = 0
        label = str(labels[idx]).strip() if idx < len(labels) and labels[idx] else ""
        found.append(
            ChartOption(song_id, name, charter, key, level, _level_text(level, subdiff, label))
        )

    sp = song_sp_level(song)
    if sp:
        special = song.get("special") if isinstance(song.get("special"), dict) else {}
        try:
            subdiff = int((special or {}).get("ExtSubdiff") or 0)
        except (TypeError, ValueError):
            subdiff = 0
        label = str((special or {}).get("ExtLevelLabel") or "").strip()
        found.append(ChartOption(song_id, name, charter, key, sp, _level_text(sp, subdiff, label)))
    return found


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


def pick_exact(charts: list[ChartOption], rng: random.Random) -> list[ChartOption] | None:
    pools = {level: [chart for chart in charts if chart.level == level] for level in EXACT_LEVELS}
    if any(not pools[level] for level in EXACT_LEVELS):
        return None
    for _ in range(_EXACT_TRIES):
        picked = _exact_once(pools, rng)
        if picked:
            return picked
    return _exact_backtrack(pools, rng)


def _exact_once(
    pools: dict[int, list[ChartOption]], rng: random.Random
) -> list[ChartOption] | None:
    used_songs: set[int] = set()
    used_charters: set[str] = set()
    chosen: list[ChartOption] = []
    order = list(EXACT_LEVELS)
    rng.shuffle(order)
    for level in order:
        options = [
            chart
            for chart in pools[level]
            if chart.song_id not in used_songs and chart.charter_key not in used_charters
        ]
        if not options:
            return None
        chart = rng.choice(options)
        chosen.append(chart)
        used_songs.add(chart.song_id)
        used_charters.add(chart.charter_key)
    return sorted(chosen, key=lambda chart: chart.level)


def _exact_backtrack(
    pools: dict[int, list[ChartOption]], rng: random.Random
) -> list[ChartOption] | None:
    order = sorted(EXACT_LEVELS, key=lambda level: (len(pools[level]), level))
    shuffled = {level: pools[level][:] for level in order}
    for items in shuffled.values():
        rng.shuffle(items)
    nodes = 0

    def walk(index: int, used_songs: set[int], used_charters: set[str]) -> list[ChartOption] | None:
        nonlocal nodes
        if index == len(order):
            return []
        for chart in shuffled[order[index]]:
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
    return sorted(found, key=lambda chart: chart.level)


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
        missing = [str(level) for level in EXACT_LEVELS if not any(chart.level == level for chart in charts)]
        if missing:
            yield event.plain_result(f"没有 {'、'.join(missing)} 级的谱")
            return
        picked = pick_exact(charts, rng)
        if not picked:
            yield event.plain_result("凑不齐 11、12、13、14 各一首，做谱人不能重复")
            return
    else:
        picked = pick_loose(charts, rng)
        if not picked:
            yield event.plain_result("凑不齐 4 首（14 级及以下，做谱人不能重复）")
            return
    yield event.plain_result(format_pack(picked, include_all=include_all, exact=exact))

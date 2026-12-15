from __future__ import annotations

import asyncio
import io
import plistlib
import re
import struct
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from .rbdx import (
    RbdxAPI,
    format_level_label,
    song_charter,
    song_sp_level,
    special_ext_id,
)
from .store import BuddyStore

DIFF_LABELS = ("B", "M", "H", "SP")
DIFF_ENTRIES = ("note_bas", "note_med", "note_har")
DIFF_SP = 3
# SPECIAL packages put the real chart in note_bas; med/har are placeholders.
SP_JSON_ENTRY_DIFF = 0
# Placeholder charts on chilundui expose a single-side note count of 1.
EMPTY_CHART_NOTES = 1
_FETCH_CONCURRENCY = 40
_JSON_TIMEOUT = 20
_JSON_HEADER_LIMIT = 8192
_LENGTH_RE = re.compile(br'"length"\s*:\s*(-?\d+)')
_NUMNOTES_RE = re.compile(br'"numnotes"\s*:\s*(-?\d+)')
ProgressCb = Callable[[int, int], Awaitable[None] | None]


@dataclass(frozen=True)
class ChartStatRow:
    song_id: int
    name: str
    charter: str
    diff: int
    level: int
    level_text: str
    notes: int
    end_ms: int

    @property
    def density(self) -> float:
        if self.end_ms <= 0:
            return 0.0
        return self.notes / (self.end_ms / 1000.0)

    @property
    def diff_label(self) -> str:
        if 0 <= self.diff < len(DIFF_LABELS):
            return DIFF_LABELS[self.diff]
        return "?"


@dataclass(frozen=True)
class CollectMeta:
    matched_charts: int
    unique_songs: int
    downloaded: int
    failed: int
    from_cache: int


def _level_text(song: dict[str, Any], diff: int, level: int) -> str:
    labels = list(song.get("levelLabels") or [])
    if diff < len(labels) and str(labels[diff] or "").strip():
        return str(labels[diff]).strip()
    subdiffs = list(song.get("subdiff") or [])
    try:
        subdiff = int(subdiffs[diff]) if diff < len(subdiffs) else 0
    except (TypeError, ValueError):
        subdiff = 0
    return format_level_label(level, subdiff)


def matching_level_charts(
    songs: list[dict[str, Any]],
    level: int | None = None,
) -> list[tuple[dict[str, Any], int]]:
    """Return (song, diff_index) for B/M/H charts. level=None means every chart."""
    out: list[tuple[dict[str, Any], int]] = []
    for song in songs:
        levels = list(song.get("level") or [])
        for diff in range(min(3, len(levels))):
            try:
                value = int(levels[diff])
            except (TypeError, ValueError):
                continue
            if level is not None and value != level:
                continue
            out.append((song, diff))
    return out


def parse_note_json_header(data: bytes) -> tuple[int, int] | None:
    """Parse raw note_*.json prefix into (per_side_notes, end_ms)."""
    m_len = _LENGTH_RE.search(data)
    m_notes = _NUMNOTES_RE.search(data)
    if m_len is None or m_notes is None:
        return None
    end_ms = int(m_len.group(1))
    notes = int(m_notes.group(1))
    if end_ms <= 0 or notes <= 0:
        return None
    return notes // 2, end_ms


def parse_package_stats(
    data: bytes,
    *,
    diffs: set[int] | None = None,
) -> dict[int, tuple[int, int]]:
    """Decrypt a .rb package and return {diff: (per_side_notes, end_ms)}.

    Kept as a fallback / offline test helper. Live /top uses note JSON instead.
    """
    from .rb_cipher import BFCodec, chart_keys

    archive = zipfile.ZipFile(io.BytesIO(data))
    try:
        info_enc = archive.read("info")
    except KeyError as exc:
        raise ValueError("package has no info") from exc

    key: bytes | None = None
    for candidate in chart_keys():
        try:
            plain = BFCodec(candidate).decipher(info_enc)
            plistlib.loads(plain)
            key = candidate
            break
        except Exception:
            continue
    if key is None:
        raise ValueError("cannot decrypt package")

    codec = BFCodec(key)
    names = set(archive.namelist())
    want = diffs if diffs is not None else {0, 1, 2}
    out: dict[int, tuple[int, int]] = {}
    for diff, entry in enumerate(DIFF_ENTRIES):
        if diff not in want or entry not in names:
            continue
        raw = codec.decipher(archive.read(entry))
        if len(raw) < 32 or not raw.startswith(b"RBFF"):
            continue
        end_ms = struct.unpack_from("<i", raw, 20)[0]
        note_count = struct.unpack_from("<h", raw, 28)[0]
        if end_ms <= 0 or note_count <= 0:
            continue
        out[diff] = (int(note_count) // 2, int(end_ms))
    return out


def note_json_url_for(song_id: int, diff: int, rbdx: RbdxAPI) -> str:
    if song_id <= 0 or diff < 0 or diff >= len(DIFF_ENTRIES):
        return ""
    base = (rbdx.settings.rbdx_image_base or "").rstrip("/")
    if not base:
        return ""
    return f"{base}/data/rbdx/level/raw/{song_id}/{DIFF_ENTRIES[diff]}.json"


def package_url_for(song: dict[str, Any], rbdx: RbdxAPI) -> str:
    raw = str(song.get("url") or "").strip()
    if raw.startswith(("http://", "https://")):
        return raw
    try:
        song_id = int(song.get("id") or 0)
    except (TypeError, ValueError):
        song_id = 0
    base = (rbdx.settings.rbdx_image_base or "").rstrip("/")
    if not base or song_id <= 0:
        return ""
    return f"{base}/data/rbdx/level/{song_id}.rb"


async def _fetch_note_json_stats(rbdx: RbdxAPI, url: str) -> tuple[int, int] | None:
    """Read only the JSON header (length/numnotes) then stop downloading the notes array."""
    if not url:
        return None
    session = await rbdx._session_get()
    timeout = aiohttp.ClientTimeout(total=_JSON_TIMEOUT, sock_connect=8)
    async with session.get(
        url,
        headers=rbdx._http_headers(accept="application/json"),
        timeout=timeout,
        proxy=rbdx._proxy(),
    ) as response:
        if response.status != 200:
            return None
        buf = bytearray()
        async for chunk in response.content.iter_chunked(2048):
            buf.extend(chunk)
            parsed = parse_note_json_header(bytes(buf))
            if parsed is not None:
                return parsed
            if len(buf) >= _JSON_HEADER_LIMIT:
                break
        return parse_note_json_header(bytes(buf))


async def ensure_song_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    songs: list[dict[str, Any]],
    needed_diffs: dict[int, set[int]],
    *,
    progress: ProgressCb | None = None,
    url_overrides: dict[tuple[int, int], str] | None = None,
) -> tuple[int, int]:
    """Fetch and cache missing chart stats from note_*.json. Returns (ok_charts, failed)."""
    todo: list[tuple[int, int]] = []
    for song in songs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        want = needed_diffs.get(song_id) or set()
        if not want:
            continue
        cached = store.get_chart_note_stats(song_id)
        for diff in sorted(want):
            if diff not in cached:
                todo.append((song_id, diff))
    if not todo:
        return 0, 0

    overrides = url_overrides or {}
    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)
    total = len(todo)
    finished = 0
    ok = 0
    failed = 0
    lock = asyncio.Lock()

    async def one(song_id: int, diff: int) -> None:
        nonlocal finished, ok, failed
        url = overrides.get((song_id, diff)) or note_json_url_for(song_id, diff, rbdx)
        tip: tuple[int, int] | None = None
        async with sem:
            try:
                tip = await _fetch_note_json_stats(rbdx, url)
            except Exception:
                tip = None
        async with lock:
            if tip is not None:
                store.upsert_chart_note_stats(song_id, {diff: tip})
                ok += 1
            else:
                failed += 1
            finished += 1
            current = finished
        if progress is not None and (current == total or current % 1000 == 0):
            maybe = progress(current, total)
            if asyncio.iscoroutine(maybe):
                await maybe

    await asyncio.gather(*(one(song_id, diff) for song_id, diff in todo))
    return ok, failed


def catalog_needed_diffs(
    songs: list[dict[str, Any]],
    level: int | None = None,
) -> dict[int, set[int]]:
    """song_id -> B/M/H diffs to cache. level=None means every published chart."""
    needed: dict[int, set[int]] = {}
    for song in songs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if song_id <= 0:
            continue
        levels = list(song.get("level") or [])
        for diff in range(min(3, len(levels))):
            try:
                value = int(levels[diff])
            except (TypeError, ValueError):
                continue
            if level is not None and value != level:
                continue
            needed.setdefault(song_id, set()).add(diff)
    return needed


def cache_coverage(
    store: BuddyStore,
    needed: dict[int, set[int]],
) -> tuple[int, int, int]:
    """Return (ready_songs, total_songs, missing_songs)."""
    ready = 0
    for song_id, want in needed.items():
        cached = store.get_chart_note_stats(song_id)
        if want.issubset(cached.keys()):
            ready += 1
    total = len(needed)
    return ready, total, total - ready


def missing_chart_count(
    store: BuddyStore,
    needed: dict[int, set[int]],
) -> int:
    """How many B/M/H charts still need a fetch."""
    missing = 0
    for song_id, want in needed.items():
        cached = store.get_chart_note_stats(song_id)
        missing += sum(1 for diff in want if diff not in cached)
    return missing


def catalog_needed_for_color(
    songs: list[dict[str, Any]],
    diff: int,
) -> tuple[dict[int, set[int]], list[dict[str, Any]]]:
    """Build cache needs for one color (B/M/H/SP)."""
    needed: dict[int, set[int]] = {}
    selected: list[dict[str, Any]] = []
    for song in songs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if song_id <= 0:
            continue
        if diff == DIFF_SP:
            if special_ext_id(song) is None or song_sp_level(song) is None:
                continue
            needed[song_id] = {DIFF_SP}
            selected.append(song)
            continue
        levels = list(song.get("level") or [])
        if diff >= len(levels):
            continue
        try:
            value = int(levels[diff])
        except (TypeError, ValueError):
            continue
        if value <= 0:
            continue
        needed[song_id] = {diff}
        selected.append(song)
    return needed, selected


def _sp_level_text(song: dict[str, Any], level: int) -> str:
    special = song.get("special") if isinstance(song.get("special"), dict) else {}
    label = str((special or {}).get("ExtLevelLabel") or "").strip()
    if label:
        return label
    try:
        subdiff = int((special or {}).get("ExtSubdiff") or 0)
    except (TypeError, ValueError):
        subdiff = 0
    return format_level_label(level, subdiff)


def level_as_float(level: int, level_text: str) -> float:
    text = str(level_text or "").strip()
    if text:
        try:
            return float(text)
        except ValueError:
            pass
    return float(level)


async def collect_diff_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    diff: int,
    *,
    progress: ProgressCb | None = None,
) -> tuple[list[ChartStatRow], CollectMeta]:
    """Collect all published charts of one color (0=B,1=M,2=H,3=SP)."""
    songs = await rbdx.fetch_catalog("custom")
    needed, selected = catalog_needed_for_color(songs, diff)
    if not needed:
        return [], CollectMeta(0, 0, 0, 0, 0)

    overrides: dict[tuple[int, int], str] = {}
    if diff == DIFF_SP:
        for song in selected:
            try:
                song_id = int(song.get("id") or 0)
            except (TypeError, ValueError):
                continue
            ext_id = special_ext_id(song)
            if ext_id is None:
                continue
            url = note_json_url_for(ext_id, SP_JSON_ENTRY_DIFF, rbdx)
            if url:
                overrides[(song_id, DIFF_SP)] = url

    ready, total, _missing = cache_coverage(store, needed)
    downloaded, failed = await ensure_song_stats(
        store,
        rbdx,
        selected,
        needed,
        progress=progress,
        url_overrides=overrides or None,
    )

    rows: list[ChartStatRow] = []
    for song in selected:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        tip = store.get_chart_note_stats(song_id).get(diff)
        if not tip:
            continue
        notes, end_ms = tip
        if notes <= EMPTY_CHART_NOTES:
            continue
        if diff == DIFF_SP:
            level_value = song_sp_level(song)
            if level_value is None:
                continue
            level_text = _sp_level_text(song, level_value)
        else:
            try:
                level_value = int((song.get("level") or [])[diff])
            except (TypeError, ValueError, IndexError):
                continue
            level_text = _level_text(song, diff, level_value)
        rows.append(
            ChartStatRow(
                song_id=song_id,
                name=str(song.get("name") or "").strip() or str(song_id),
                charter=song_charter(song),
                diff=diff,
                level=level_value,
                level_text=level_text,
                notes=notes,
                end_ms=end_ms,
            )
        )
    meta = CollectMeta(
        matched_charts=sum(len(v) for v in needed.values()),
        unique_songs=total,
        downloaded=downloaded,
        failed=failed,
        from_cache=ready,
    )
    return rows, meta


async def collect_level_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    level: int | None = None,
    *,
    progress: ProgressCb | None = None,
) -> tuple[list[ChartStatRow], CollectMeta]:
    """Collect chart stats for one integer level, or every published chart when level is None."""
    songs = await rbdx.fetch_catalog("custom")
    pairs = matching_level_charts(songs, level)
    if not pairs:
        return [], CollectMeta(0, 0, 0, 0, 0)

    by_id = {int(song["id"]): song for song, _diff in pairs if song.get("id")}
    needed = catalog_needed_diffs(songs, level)
    ready, total, _missing = cache_coverage(store, needed)
    from_cache = ready

    downloaded, failed = await ensure_song_stats(
        store, rbdx, list(by_id.values()), needed, progress=progress
    )

    rows: list[ChartStatRow] = []
    for song, diff in pairs:
        try:
            song_id = int(song.get("id") or 0)
            level_value = int((song.get("level") or [])[diff])
        except (TypeError, ValueError, IndexError):
            continue
        cached = store.get_chart_note_stats(song_id)
        tip = cached.get(diff)
        if not tip:
            continue
        notes, end_ms = tip
        if notes <= EMPTY_CHART_NOTES:
            continue
        rows.append(
            ChartStatRow(
                song_id=song_id,
                name=str(song.get("name") or "").strip() or str(song_id),
                charter=song_charter(song),
                diff=diff,
                level=level_value,
                level_text=_level_text(song, diff, level_value),
                notes=notes,
                end_ms=end_ms,
            )
        )
    meta = CollectMeta(
        matched_charts=len(pairs),
        unique_songs=total,
        downloaded=downloaded,
        failed=failed,
        from_cache=from_cache,
    )
    return rows, meta

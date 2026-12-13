from __future__ import annotations

import asyncio
import io
import plistlib
import struct
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from .rbdx import RbdxAPI, format_level_label, song_charter
from .store import BuddyStore

DIFF_LABELS = ("B", "M", "H")
DIFF_ENTRIES = ("note_bas", "note_med", "note_har")
_FETCH_CONCURRENCY = 20
_PACKAGE_TIMEOUT = 45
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


def matching_level_charts(songs: list[dict[str, Any]], level: int) -> list[tuple[dict[str, Any], int]]:
    """Return (song, diff_index) for every B/M/H chart whose integer level matches."""
    out: list[tuple[dict[str, Any], int]] = []
    for song in songs:
        levels = list(song.get("level") or [])
        for diff in range(min(3, len(levels))):
            try:
                value = int(levels[diff])
            except (TypeError, ValueError):
                continue
            if value == level:
                out.append((song, diff))
    return out


def parse_package_stats(
    data: bytes,
    *,
    diffs: set[int] | None = None,
) -> dict[int, tuple[int, int]]:
    """Decrypt a .rb package and return {diff: (per_side_notes, end_ms)}."""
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


async def _download_package(rbdx: RbdxAPI, url: str) -> bytes:
    if not url:
        return b""
    session = await rbdx._session_get()
    timeout = aiohttp.ClientTimeout(total=_PACKAGE_TIMEOUT, sock_connect=10)
    async with session.get(
        url,
        headers=rbdx._http_headers(accept="*/*"),
        timeout=timeout,
        proxy=rbdx._proxy(),
    ) as response:
        if response.status != 200:
            return b""
        return await response.read()


async def ensure_song_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    songs: list[dict[str, Any]],
    needed_diffs: dict[int, set[int]],
    *,
    progress: ProgressCb | None = None,
) -> tuple[int, int]:
    """Fetch and cache missing chart stats. Returns (downloaded_ok, failed)."""
    todo: list[tuple[dict[str, Any], set[int]]] = []
    for song in songs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        want = needed_diffs.get(song_id) or set()
        if not want:
            continue
        cached = store.get_chart_note_stats(song_id)
        if want.issubset(cached.keys()):
            continue
        todo.append((song, want))
    if not todo:
        return 0, 0

    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)
    loop = asyncio.get_running_loop()
    total = len(todo)
    finished = 0
    ok = 0
    failed = 0
    lock = asyncio.Lock()

    async def one(song: dict[str, Any], want: set[int]) -> None:
        nonlocal finished, ok, failed
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            async with lock:
                finished += 1
                failed += 1
            return
        url = package_url_for(song, rbdx)
        data = b""
        async with sem:
            try:
                data = await _download_package(rbdx, url)
            except Exception:
                data = b""
        parsed: dict[int, tuple[int, int]] = {}
        if data:
            try:
                parsed = await loop.run_in_executor(
                    None,
                    lambda: parse_package_stats(data, diffs=want),
                )
            except Exception:
                parsed = {}
        async with lock:
            if parsed:
                store.upsert_chart_note_stats(song_id, parsed)
                ok += 1
            else:
                failed += 1
            finished += 1
            current = finished
        if progress is not None and (current == total or current % 25 == 0):
            maybe = progress(current, total)
            if asyncio.iscoroutine(maybe):
                await maybe

    await asyncio.gather(*(one(song, want) for song, want in todo))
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


async def warm_chart_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    *,
    level: int | None = None,
    progress: ProgressCb | None = None,
) -> CollectMeta:
    """Download missing packages into SQLite cache for one level or the whole catalog."""
    songs = await rbdx.fetch_catalog("custom")
    needed = catalog_needed_diffs(songs, level)
    if not needed:
        return CollectMeta(0, 0, 0, 0, 0)
    by_id = {int(song["id"]): song for song in songs if song.get("id") and int(song["id"]) in needed}
    ready, total, _missing = cache_coverage(store, needed)
    downloaded, failed = await ensure_song_stats(
        store, rbdx, list(by_id.values()), needed, progress=progress
    )
    chart_count = sum(len(diffs) for diffs in needed.values())
    return CollectMeta(
        matched_charts=chart_count,
        unique_songs=total,
        downloaded=downloaded,
        failed=failed,
        from_cache=ready,
    )


async def collect_level_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    level: int,
    *,
    progress: ProgressCb | None = None,
) -> tuple[list[ChartStatRow], CollectMeta]:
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

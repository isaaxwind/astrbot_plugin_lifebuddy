from __future__ import annotations

import asyncio
import io
import plistlib
import struct
import zipfile
from dataclasses import dataclass
from typing import Any

import aiohttp

from .rbdx import RbdxAPI, format_level_label, song_charter
from .store import BuddyStore

DIFF_LABELS = ("B", "M", "H")
DIFF_ENTRIES = ("note_bas", "note_med", "note_har")
_FETCH_CONCURRENCY = 8
_PACKAGE_TIMEOUT = 90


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


def parse_package_stats(data: bytes) -> dict[int, tuple[int, int]]:
    """Decrypt a .rb package and return {diff: (per_side_notes, end_ms)}."""
    from dade.common.bfcodec import BFCodec
    from dade.rbplus.cipher import chart_keys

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
    out: dict[int, tuple[int, int]] = {}
    for diff, entry in enumerate(DIFF_ENTRIES):
        if entry not in names:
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
    timeout = aiohttp.ClientTimeout(total=_PACKAGE_TIMEOUT, sock_connect=15)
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
) -> None:
    """Fetch and cache missing chart stats for song_id -> diffs."""
    todo: list[dict[str, Any]] = []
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
        todo.append(song)
    if not todo:
        return

    sem = asyncio.Semaphore(_FETCH_CONCURRENCY)
    loop = asyncio.get_running_loop()

    async def one(song: dict[str, Any]) -> None:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            return
        url = package_url_for(song, rbdx)
        async with sem:
            try:
                data = await _download_package(rbdx, url)
            except Exception:
                return
        if not data:
            return
        try:
            parsed = await loop.run_in_executor(None, parse_package_stats, data)
        except Exception:
            return
        if parsed:
            store.upsert_chart_note_stats(song_id, parsed)

    await asyncio.gather(*(one(song) for song in todo))


async def collect_level_stats(
    store: BuddyStore,
    rbdx: RbdxAPI,
    level: int,
) -> list[ChartStatRow]:
    songs = await rbdx.fetch_catalog("custom")
    pairs = matching_level_charts(songs, level)
    if not pairs:
        return []

    by_id = {int(song["id"]): song for song, _diff in pairs if song.get("id")}
    needed: dict[int, set[int]] = {}
    for song, diff in pairs:
        try:
            song_id = int(song.get("id") or 0)
        except (TypeError, ValueError):
            continue
        needed.setdefault(song_id, set()).add(diff)

    await ensure_song_stats(store, rbdx, list(by_id.values()), needed)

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
    return rows

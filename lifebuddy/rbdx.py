from __future__ import annotations

import asyncio
import random
import re
import socket
import tempfile
import time
import json
from pathlib import Path
from typing import Any

import aiohttp

from .settings import Settings

BOT_PATH_PREFIXES = ("/bot",)

# arcade/test 匿名会被 downloadall 清掉；ayulsam 的 AccessLevel 足够看这两类
CATALOG_USER = "ayulsam"
CATALOG_KINDS = frozenset({"custom", "arcade", "test", "test_all", "brit"})
CATALOG_TYPE_BY_KIND = {
    "custom": "custom",
    "arcade": "arcade",
    "test": "test_inner",
    "test_all": "test",
}
CATALOG_KIND_ALIASES = {
    "custom": "custom",
    "arcade": "arcade",
    "test": "test",
    "test_all": "test_all",
    "testall": "test_all",
    "自制": "custom",
    "街机": "arcade",
    "内测": "test",
    "wip": "test",
    "全内测": "test_all",
    "brit": "brit",
    "英国人": "brit",
    "mendes": "brit",
}
CATALOG_KIND_LABELS = {
    "custom": "自制谱",
    "arcade": "街机谱",
    "test": "内测谱",
    "test_all": "全部内测谱",
    "brit": "英国人谱面",
}
SEARCH_KIND_ORDER = ("custom", "arcade", "test", "brit")
CATALOG_TTL_SEC = 600
CATALOG_FAIL_COOLDOWN_SEC = 60
HTTP_UA = "Mozilla/5.0 (compatible; lifebuddy/1.0)"


def parse_catalog_kind(token: str) -> str | None:
    return CATALOG_KIND_ALIASES.get((token or "").strip().lower())


def hide_charter(kind: str) -> bool:
    return kind in ("brit", "arcade")


def catalog_kind_label(kind: str) -> str:
    return CATALOG_KIND_LABELS.get(kind, "自制谱")


def is_wip_kind(kind: str) -> bool:
    return kind in ("test", "test_all", "brit")


def song_matches_query(song: dict[str, Any], query: str, *, include_id: bool = True) -> bool:
    raw = (query or "").strip()
    if not raw:
        return True
    ext = special_ext_id(song)
    parts = [str(song.get("name", "")), str(song.get("artist", ""))]
    if include_id:
        parts.append(str(song.get("id", "")))
        if ext:
            parts.append(str(ext))
    parts.append(song_charter(song))
    blob = " ".join(parts)
    pattern = compile_search_pattern(raw)
    if pattern is not None:
        return any(pattern.search(part) for part in parts if part) or bool(pattern.search(blob))
    needle = raw.lower()
    return needle in blob.lower()


def compile_search_pattern(query: str) -> re.Pattern[str] | None:
    raw = (query or "").strip()
    if len(raw) >= 2 and raw.startswith("/") and raw.endswith("/"):
        try:
            return re.compile(raw[1:-1], re.I)
        except re.error:
            return None
    if "*" not in raw and "?" not in raw:
        return None
    chunks: list[str] = []
    for ch in raw:
        if ch == "*":
            chunks.append(".*")
        elif ch == "?":
            chunks.append(".")
        else:
            chunks.append(re.escape(ch))
    try:
        return re.compile("".join(chunks), re.I)
    except re.error:
        return None


def song_charter(song: dict[str, Any]) -> str:
    for key in ("Charter", "charter", "chart_author", "ChartAuthor", "chartAuthor"):
        value = str(song.get(key) or "").strip()
        if value:
            return value
    return ""


def _log_warning(message: str, *args: Any) -> None:
    try:
        from astrbot.api import logger

        logger.warning(message, *args)
    except Exception:
        print(message % args if args else message)


def _looks_like_image(data: bytes) -> bool:
    return data.startswith((b"\x89PNG", b"\xff\xd8\xff", b"RIFF", b"GIF8"))


def format_level_label(level: int, subdiff: int = 0) -> str:
    if level <= 0:
        return ""
    if subdiff <= 0:
        return str(level)
    shown = subdiff - 8 if level in (14, 16) else subdiff
    return f"{level}.{shown}"


def diff_level_bits(
    song: dict[str, Any],
    *,
    labels: tuple[str, ...] = ("B", "M", "H"),
) -> list[str]:
    levels = list(song.get("level") or [])
    subdiffs = list(song.get("subdiff") or [])
    level_labels = list(song.get("levelLabels") or [])
    bits: list[str] = []
    for idx, label in enumerate(labels):
        try:
            level = int(levels[idx] if idx < len(levels) else 0)
        except (TypeError, ValueError):
            level = 0
        if level <= 0:
            continue
        if idx < len(level_labels) and level_labels[idx]:
            bits.append(f"{label}{level_labels[idx]}")
            continue
        try:
            subdiff = int(subdiffs[idx] if idx < len(subdiffs) else 0)
        except (TypeError, ValueError):
            subdiff = 0
        shown = format_level_label(level, subdiff)
        bits.append(f"{label}{shown}")
    sp = song_sp_level(song)
    if sp:
        special = song.get("special") if isinstance(song.get("special"), dict) else {}
        sp_label = str((special or {}).get("ExtLevelLabel") or "")
        if sp_label:
            bits.append(f"SP{sp_label}")
        else:
            sp_sub = int((special or {}).get("ExtSubdiff") or 0)
            bits.append(f"SP{format_level_label(sp, sp_sub)}")
    return bits


def song_sp_level(song: dict[str, Any]) -> int | None:
    special = song.get("special")
    if not isinstance(special, dict):
        return None
    try:
        n = int(special.get("ExtLevel") or 0)
    except (TypeError, ValueError):
        return None
    return n if n > 0 else None


def special_ext_id(song: dict[str, Any]) -> int | None:
    if str(song.get("hasSpecial", True)).lower() in ("false", "0"):
        return None
    special = song.get("special") or {}
    try:
        ext = special.get("ExtID") if isinstance(special, dict) else None
        n = int(ext or song.get("specialID") or song.get("specialId") or 0)
    except (TypeError, ValueError):
        return None
    return n if n > 0 and str(n) != str(song.get("id")) else None


def is_standalone_special(song: dict[str, Any], special_ids: set[int]) -> bool:
    try:
        sid = int(song.get("id") or 0)
    except (TypeError, ValueError):
        sid = 0
    if sid and sid in special_ids:
        return True
    name = str(song.get("name") or "").strip().upper()
    return name.endswith("(SPECIAL)") and not song.get("special")


def linked_catalog(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep the SP package's own metadata when the catalog includes both rows."""
    special_ids = {ext for song in raw if (ext := special_ext_id(song)) is not None}
    by_id = {str(song.get("id")): song for song in raw}
    catalog = []
    for song in raw:
        if is_standalone_special(song, special_ids):
            continue
        ext = special_ext_id(song)
        if ext and str(ext) in by_id:
            special = dict(song["special"]) if isinstance(song.get("special"), dict) else {}
            special.update(ExtID=ext, linkedSong=by_id[str(ext)])
            song = {**song, "special": special}
        catalog.append(song)
    return catalog


def active_levels(song: dict[str, Any]) -> list[int]:
    out: list[int] = []
    for value in song.get("level") or []:
        try:
            level = int(value)
        except (TypeError, ValueError):
            continue
        if level > 0:
            out.append(level)
    sp = song_sp_level(song)
    if sp:
        out.append(sp)
    return out


def filter_by_level(songs: list[dict[str, Any]], level: int) -> list[dict[str, Any]]:
    return [song for song in songs if level in active_levels(song)]


def pick_random_song(
    songs: list[dict[str, Any]], level: int | None = None
) -> tuple[dict[str, Any], bool] | None:
    pool: list[tuple[dict[str, Any], bool]] = []
    for song in songs:
        bmh: list[int] = []
        for value in song.get("level") or []:
            try:
                n = int(value)
            except (TypeError, ValueError):
                continue
            if n > 0:
                bmh.append(n)
        sp = song_sp_level(song)
        if level is None:
            pool.append((song, False))
            if sp:
                pool.append((song, True))
            continue
        if level in bmh:
            pool.append((song, False))
        if sp == level:
            pool.append((song, True))
    if not pool:
        return None
    return random.choice(pool)


def jacket_id_for_song(song: dict[str, Any], *, sp: bool = False) -> int:
    if sp:
        ext = special_ext_id(song)
        if ext:
            return ext
    return int(song["id"])


def parse_level_spec(token: str) -> int | str | None:
    raw = token.strip()
    if not raw:
        return None
    lowered = raw.lower().replace("等级", "")
    lowered = lowered.replace("lvl", "").replace("lv", "").strip()
    if re.fullmatch(r"\d+\.\d+", lowered):
        major = int(lowered.split(".", 1)[0])
        if 1 <= major <= 20:
            return lowered
        return None
    if re.fullmatch(r"\d+", lowered):
        level = int(lowered)
        if 1 <= level <= 20:
            return level
    return None


def parse_level_token(token: str) -> int | None:
    spec = parse_level_spec(token)
    return spec if isinstance(spec, int) else None


def _song_chart_labels(song: dict[str, Any]) -> list[tuple[str, bool]]:
    labels: list[tuple[str, bool]] = []
    for idx, label in enumerate(list(song.get("levelLabels") or [])[:3]):
        text = str(label or "").strip()
        if text:
            labels.append((text, False))
    if not labels:
        for idx, label in enumerate(("B", "M", "H")):
            bits = diff_level_bits(song, labels=(label,))
            if bits:
                labels.append((bits[0][1:], False))
    special = song.get("special") if isinstance(song.get("special"), dict) else {}
    sp_label = str((special or {}).get("ExtLevelLabel") or "").strip()
    if sp_label:
        labels.append((sp_label, True))
    elif song_sp_level(song):
        sp_bits = diff_level_bits(song, labels=("SP",))
        if sp_bits:
            labels.append((sp_bits[0][2:], True))
    return labels


def song_level_pick_flags(song: dict[str, Any], level_spec: int | str) -> list[bool]:
    if isinstance(level_spec, int):
        flags: list[bool] = []
        levels = list(song.get("level") or [])
        for idx, value in enumerate(levels[:3]):
            try:
                level = int(value)
            except (TypeError, ValueError):
                continue
            if level > 0 and level == level_spec:
                flags.append(False)
        sp = song_sp_level(song)
        if sp == level_spec:
            flags.append(True)
        return flags
    needle = str(level_spec).lower()
    return [is_sp for label, is_sp in _song_chart_labels(song) if label.lower() == needle]


def build_rbdx_pick_pool(
    songs: list[dict[str, Any]],
    level_spec: int | str | None = None,
    query: str = "",
) -> list[tuple[dict[str, Any], bool]]:
    pool: list[tuple[dict[str, Any], bool]] = []
    seen: set[tuple[int, bool]] = set()

    def add(song: dict[str, Any], is_sp: bool) -> None:
        try:
            sid = int(song.get("id") or 0)
        except (TypeError, ValueError):
            return
        key = (sid, is_sp)
        if key in seen:
            return
        seen.add(key)
        pool.append((song, is_sp))

    if level_spec is not None:
        for song in songs:
            for is_sp in song_level_pick_flags(song, level_spec):
                add(song, is_sp)

    if query.strip():
        for song in songs:
            if not song_matches_query(song, query, include_id=False):
                continue
            add(song, False)
            if song_sp_level(song):
                add(song, True)

    if level_spec is None and not query.strip():
        for song in songs:
            add(song, False)
            if song_sp_level(song):
                add(song, True)
    return pool


class RbdxAPI:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._session: aiohttp.ClientSession | None = None
        self._chart_image_lock = asyncio.Lock()
        self._catalogs: dict[str, list[dict[str, Any]]] = {}
        self._catalog_at: dict[str, float] = {}
        self._catalog_url: dict[str, str] = {}
        self._fail_until: dict[str, float] = {}
        self._sp_meta: dict[int, tuple[float, dict[str, Any] | None]] = {}
        self._sp_locks: dict[int, asyncio.Lock] = {}
        self._sp_limit = asyncio.Semaphore(6)

    def jacket_url(self, song_id: int) -> str:
        return f"{self.settings.rbdx_image_base}/data/rbdx/image/song/{song_id}.png"

    async def _reset_session(self) -> None:
        session = self._session
        self._session = None
        if session and not session.closed:
            try:
                await session.close()
            except Exception:
                pass

    async def _session_get(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(
                family=socket.AF_INET,
                ttl_dns_cache=300,
                ssl=True,
            )
            self._session = aiohttp.ClientSession(
                connector=connector,
                trust_env=True,
            )
        return self._session

    def _proxy(self) -> str | None:
        raw = (self.settings.rbdx_http_proxy or "").strip()
        return raw or None

    def _jacket_proxy(self, url: str) -> str | None:
        base = (self.settings.rbdx_image_base or "").rstrip("/")
        if base and "chilundui.com" not in base and url.startswith(base):
            return None
        return self._proxy()

    def _http_headers(self, *, accept: str = "*/*") -> dict[str, str]:
        return {
            "User-Agent": HTTP_UA,
            "Accept": accept,
        }

    def _can_fetch_jacket(self, url: str) -> bool:
        base = (self.settings.rbdx_image_base or "").rstrip("/")
        if base and url.startswith(base):
            return True
        return "chilundui.com" in url

    def _is_remywiki(self, url: str) -> bool:
        return "remywiki.com" in (url or "").lower()

    async def image_file(self, url: str, *, external: bool = False) -> str:
        """把夹克拉到本地。CDN 夹克走常驻会话；remywiki / 自定义链接只试一次，失败回原 URL。"""
        if not url or not url.startswith(("http://", "https://")):
            return url
        remy = self._is_remywiki(url)
        if not remy and not self._can_fetch_jacket(url) and not external:
            return url
        isolated = remy or (external and not self._can_fetch_jacket(url))
        timeout = aiohttp.ClientTimeout(
            total=8 if isolated else 12,
            sock_connect=3 if isolated else 4,
        )
        if remy:
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/122.0.0.0 Safari/537.36"
                ),
                "Accept": "image/png,image/jpeg,image/webp,image/*,*/*;q=0.8",
                "Referer": "https://remywiki.com/",
            }
        else:
            headers = self._http_headers(accept="image/png,image/jpeg,image/webp,*/*")
        try:
            data = await self._read_image_bytes(url, headers, timeout, isolated=isolated)
        except Exception as exc:
            _log_warning("RBDX jacket fail: %s (%s)", exc, url)
            return url
        if not data or not _looks_like_image(data):
            _log_warning("RBDX jacket not an image (%s bytes): %s", len(data or b""), url)
            return url
        suffix = ".jpg" if data.startswith(b"\xff\xd8\xff") else ".png"
        path = Path(tempfile.gettempdir()) / f"lifebuddy_{abs(hash(url)) % 10**10}{suffix}"
        path.write_bytes(data)
        return str(path)

    async def _read_image_bytes(
        self,
        url: str,
        headers: dict[str, str],
        timeout: aiohttp.ClientTimeout,
        *,
        isolated: bool,
    ) -> bytes:
        proxy = self._jacket_proxy(url)
        if isolated:
            connector = aiohttp.TCPConnector(family=socket.AF_INET, ssl=True)
            async with aiohttp.ClientSession(connector=connector, trust_env=True) as session:
                async with session.get(
                    url, headers=headers, timeout=timeout, proxy=proxy
                ) as response:
                    if response.status != 200:
                        _log_warning("RBDX jacket HTTP %s: %s", response.status, url)
                        return b""
                    return await response.read()
        session = await self._session_get()
        async with session.get(
            url, headers=headers, timeout=timeout, proxy=proxy
        ) as response:
            if response.status != 200:
                _log_warning("RBDX jacket HTTP %s: %s", response.status, url)
                return b""
            return await response.read()

    def _catalog_url_for(self, kind: str) -> str:
        if kind not in CATALOG_TYPE_BY_KIND:
            kind = "custom"
        type_name = CATALOG_TYPE_BY_KIND.get(kind, "custom")
        url = f"{self.settings.rbdx_api_base}/bot/downloadall/?type={type_name}"
        if kind in ("arcade", "test", "test_all"):
            url += f"&user={CATALOG_USER}"
        return url

    async def fetch_chart_image(self, song_id: int, difficulty: str = "H", *, restricted: bool = False) -> str:
        """Fetch and preserve one complete PNG from the editor exporter."""
        from .chart_image import store_chart_image
        from .image_cache import ImageCache

        params: dict[str, Any] = {"songId": int(song_id), "difficulty": difficulty}
        if restricted:
            params["user"] = CATALOG_USER
        url = f"{self.settings.rbdx_api_base}/bot/chart-image/"
        headers = self._bot_headers()
        headers["Accept"] = "image/png"
        async with self._chart_image_lock:
            session = await self._session_get()
            for attempt in range(3):
                async with session.get(
                    url, params=params, headers=headers, proxy=self._proxy(),
                    timeout=aiohttp.ClientTimeout(total=90),
                ) as response:
                    if response.status == 429 and attempt < 2:
                        await response.read()
                        await asyncio.sleep(3)
                        continue
                    if response.status == 404:
                        raise RuntimeError("该难度没有 raw 谱面，或谱面尚未开放")
                    if response.status != 200:
                        raise RuntimeError(f"导图接口 HTTP {response.status}")
                    if response.content_type != "image/png":
                        raise RuntimeError("导图接口没有返回 PNG")
                    limit = 128 * 1024 * 1024
                    if response.content_length is not None and response.content_length > limit:
                        raise RuntimeError("谱面图片超过 128 MB")
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        if len(data) + len(chunk) > limit:
                            raise RuntimeError("谱面图片超过 128 MB")
                        data.extend(chunk)
                    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                        raise RuntimeError("导图接口返回的 PNG 无效")
                    try:
                        columns = int(response.headers["X-Chart-Columns"])
                        width = int(response.headers["X-Chart-Column-Width"])
                        gap = int(response.headers.get("X-Chart-Gap", "16"))
                    except (KeyError, ValueError) as exc:
                        raise RuntimeError("导图接口缺少有效布局信息") from exc
                cache = ImageCache()
                return await asyncio.to_thread(store_chart_image, bytes(data), columns, width, gap, cache)
        raise RuntimeError("导图接口繁忙，请稍后重试")

    async def fetch_custom_catalog(self, *, force: bool = False) -> list[dict[str, Any]]:
        return await self.fetch_catalog("custom", force=force)

    async def fetch_brit_catalog(self, *, force: bool = False) -> list[dict[str, Any]]:
        all_test, inner = await asyncio.gather(
            self.fetch_catalog("test_all", force=force),
            self.fetch_catalog("test", force=force),
        )
        inner_ids: set[int] = set()
        for song in inner:
            try:
                inner_ids.add(int(song["id"]))
            except (TypeError, ValueError, KeyError):
                continue
        return [
            song
            for song in all_test
            if int(song.get("id") or 0) not in inner_ids
        ]

    async def fetch_catalog(self, kind: str = "custom", *, force: bool = False) -> list[dict[str, Any]]:
        if kind == "brit":
            return await self.fetch_brit_catalog(force=force)
        if kind not in CATALOG_TYPE_BY_KIND:
            kind = "custom"
        now = time.monotonic()
        cached = self._catalogs.get(kind) or []
        at = self._catalog_at.get(kind, 0.0)
        fail_until = self._fail_until.get(kind, 0.0)
        if not force and cached and (now - at) < CATALOG_TTL_SEC:
            return cached
        if not force and now < fail_until:
            return cached

        timeout = aiohttp.ClientTimeout(total=15)
        headers = self._http_headers(accept="application/json")
        url = self._catalog_url_for(kind)
        last_error: Exception | None = None
        data: Any = None
        try:
            session = await self._session_get()
            async with session.get(
                url,
                headers=headers,
                timeout=timeout,
                proxy=self._proxy(),
            ) as response:
                if response.status != 200:
                    last_error = RuntimeError(f"{url} HTTP {response.status}")
                else:
                    data = await response.json(content_type=None)
        except Exception as exc:
            last_error = exc
            await self._reset_session()

        songs = data.get("songs") if isinstance(data, dict) else None
        if isinstance(songs, list):
            raw = [song for song in songs if isinstance(song, dict) and song.get("id")]
            catalog = linked_catalog(raw)
            self._catalogs[kind] = catalog
            self._catalog_at[kind] = now
            self._catalog_url[kind] = url
            self._fail_until[kind] = 0.0
            return catalog

        if last_error is None:
            last_error = RuntimeError(f"{url} 没有 songs 列表")
        self._fail_until[kind] = now + CATALOG_FAIL_COOLDOWN_SEC
        if last_error:
            _log_warning("RBDX catalog skip: %s", last_error)
        return cached

    async def random_custom(
        self,
        level_spec: int | str | None = None,
        kind: str = "custom",
        query: str = "",
    ) -> tuple[dict[str, Any], bool] | None:
        songs = await self.fetch_catalog(kind)
        pool = build_rbdx_pick_pool(songs, level_spec, query)
        if not pool:
            return None
        return random.choice(pool)

    async def search_published(
        self, query: str, limit: int | None = None, kind: str = "custom"
    ) -> list[dict[str, Any]]:
        needle = (query or "").strip()
        if not needle:
            return []
        songs = await self.fetch_catalog(kind)
        hits: list[dict[str, Any]] = []
        for song in songs:
            if not song_matches_query(song, needle):
                continue
            hits.append(self._to_search_card(song))
            if limit is not None and len(hits) >= limit:
                break
        return hits

    async def search_grouped(
        self, query: str, kinds: list[str], limit: int | None = None
    ) -> dict[str, list[dict[str, Any]]]:
        fetched = await asyncio.gather(
            *[self.search_published(query, limit=limit, kind=kind) for kind in kinds]
        )
        return {kind: hits for kind, hits in zip(kinds, fetched)}

    def _to_search_card(self, song: dict[str, Any]) -> dict[str, Any]:
        levels = active_levels(song)
        padded = (song.get("level") or []) + [0, 0, 0]
        subdiffs = (song.get("subdiff") or []) + [0, 0, 0]
        level_labels = (song.get("levelLabels") or []) + ["", "", ""]
        return {
            "id": int(song["id"]),
            "name": song.get("name") or "",
            "artist": song.get("artist") or "",
            "chart_author": song_charter(song),
            "pack_id": None,
            "pack_name": "",
            "levels": {
                "b": padded[0] or None,
                "n": padded[1] or None,
                "h": padded[2] or None,
                "sp": song_sp_level(song),
            },
            "subdiffs": {
                "b": subdiffs[0] or None,
                "n": subdiffs[1] or None,
                "h": subdiffs[2] or None,
                "sp": int((song.get("special") or {}).get("ExtSubdiff") or 0) or None,
            },
            "levelLabels": {
                "b": level_labels[0] or None,
                "n": level_labels[1] or None,
                "h": level_labels[2] or None,
                "sp": (song.get("special") or {}).get("ExtLevelLabel"),
            },
            "matched_levels": levels,
            "level": song.get("level"),
            "subdiff": song.get("subdiff"),
        }

    def _bot_headers(self) -> dict[str, str]:
        headers = self._http_headers(accept="application/json")
        token = (self.settings.rbdx_bot_token or "").strip()
        if token:
            headers["X-Bot-Token"] = token
        return headers

    async def _bot_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        session = await self._session_get()
        timeout = aiohttp.ClientTimeout(total=30)
        headers = self._bot_headers()
        last_error: Exception | None = None
        for prefix in BOT_PATH_PREFIXES:
            url = f"{self.settings.rbdx_api_base}{prefix}{path}"
            try:
                async with session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=timeout,
                    proxy=self._proxy(),
                ) as response:
                    text = await response.text()
                    if response.status >= 400:
                        last_error = RuntimeError(f"{url} HTTP {response.status}: {text[:300]}")
                        if response.status == 404:
                            continue
                        raise last_error
                    if not text:
                        return {}
                    data = json.loads(text)
            except RuntimeError:
                raise
            except Exception as exc:
                last_error = exc
                await self._reset_session()
                continue
            if isinstance(data, dict) and data.get("ok") is False:
                raise RuntimeError(str(data.get("error") or data))
            return data
        if last_error:
            raise last_error
        raise RuntimeError(f"bot api {path} failed")

    async def fetch_song_meta(
        self, song_id: int, difficulty: int | None = None
    ) -> dict[str, Any] | None:
        params: dict[str, Any] = {"songId": int(song_id)}
        if difficulty is not None:
            params["difficulty"] = int(difficulty)
        data = await self._bot_request("GET", "/song", params=params)
        song = data.get("song") if isinstance(data, dict) else None
        return song if isinstance(song, dict) else None

    async def fetch_special_meta(self, ext_id: int) -> dict[str, Any] | None:
        """The parent song's difficulty=3 still returns the parent charter."""
        async with self._sp_locks.setdefault(ext_id, asyncio.Lock()):
            expires, cached = self._sp_meta.get(ext_id, (0, None))
            if time.monotonic() < expires:
                return cached
            async with self._sp_limit:
                try:
                    meta = await asyncio.wait_for(self.fetch_song_meta(ext_id), timeout=6)
                except (aiohttp.ClientError, TimeoutError, RuntimeError, ValueError, OSError):
                    meta = None
            if meta and str(meta.get("songId", meta.get("id", ext_id))) != str(ext_id):
                meta = None
            ttl = CATALOG_TTL_SEC if meta and song_charter(meta) else CATALOG_FAIL_COOLDOWN_SEC
            self._sp_meta[ext_id] = (time.monotonic() + ttl, meta)
            return meta

    async def fetch_recent_play(self, account_name: str) -> dict[str, Any] | None:
        data = await self._bot_request(
            "GET", "/recent", params={"accountName": account_name}
        )
        play = data.get("play") if isinstance(data, dict) else None
        return play if isinstance(play, dict) else None

    async def lookup_accounts_by_player_id(self, player_id: str) -> list[str]:
        data = await self._bot_request("GET", "/accounts", params={"playerId": player_id})
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, list):
            return []
        return [str(name) for name in accounts if str(name).strip()]

    async def lookup_accounts(self, token: str) -> list[str]:
        token = (token or "").strip()
        if not token:
            return []
        if re.fullmatch(r"\d{4}", token):
            return await self.lookup_accounts_by_player_id(token)
        data = await self._bot_request("GET", "/accounts", params={"accountName": token})
        accounts = data.get("accounts") if isinstance(data, dict) else None
        if not isinstance(accounts, list):
            return []
        return [str(name) for name in accounts if str(name).strip()]

    async def fetch_user_profile(self, token: str) -> dict[str, Any] | None:
        token = (token or "").strip()
        if not token:
            return None
        params = (
            {"playerId": token}
            if re.fullmatch(r"\d{4}", token)
            else {"accountName": token}
        )
        data = await self._bot_request("GET", "/user", params=params)
        if isinstance(data, dict) and data.get("ambiguous"):
            return data
        user = data.get("user") if isinstance(data, dict) else None
        return user if isinstance(user, dict) else None

    async def verify_password(self, account_name: str, password: str) -> bool:
        try:
            data = await self._bot_request(
                "POST",
                "/verify",
                json_body={"accountName": account_name, "password": password},
            )
        except RuntimeError as exc:
            text = str(exc)
            if "401" in text or "403" in text:
                return False
            raise
        if not isinstance(data, dict):
            return False
        return bool(data.get("ok")) and bool(data.get("accountName"))

    async def catalog_has_id(self, kind: str, song_id: int) -> bool:
        try:
            songs = await self.fetch_catalog(kind)
        except Exception:
            return False
        target = int(song_id)
        return any(int(song.get("id") or 0) == target for song in songs)

    async def list_advice(self, account_name: str | None = None) -> list[dict[str, Any]]:
        params = {}
        if account_name:
            params["accountName"] = account_name
        data = await self._bot_request("GET", "/advice", params=params or None)
        items = data.get("items") if isinstance(data, dict) else None
        return items if isinstance(items, list) else []

    async def list_advice_comments(self, song_id: int) -> list[dict[str, Any]]:
        data = await self._bot_request(
            "GET", "/advice/comments", params={"songId": int(song_id)}
        )
        comments = data.get("comments") if isinstance(data, dict) else None
        return comments if isinstance(comments, list) else []

    async def upsert_advice_comment(
        self,
        account_name: str,
        song_id: int,
        comment: str,
        is_ok: int = 1,
    ) -> dict[str, Any]:
        data = await self._bot_request(
            "POST",
            "/advice/comments",
            json_body={
                "accountName": account_name,
                "songId": int(song_id),
                "comment": comment,
                "isOk": int(is_ok),
            },
        )
        return data if isinstance(data, dict) else {"ok": True}

    async def delete_advice_comment(
        self,
        *,
        comment_id: int | None = None,
        account_name: str | None = None,
        song_id: int | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {}
        if comment_id is not None:
            body["id"] = int(comment_id)
        if account_name:
            body["accountName"] = account_name
        if song_id is not None:
            body["songId"] = int(song_id)
        data = await self._bot_request("DELETE", "/advice/comments", json_body=body)
        return data if isinstance(data, dict) else {"ok": True}

    async def list_subdiff(self, account_name: str | None = None) -> list[dict[str, Any]]:
        params = {}
        if account_name:
            params["accountName"] = account_name
        data = await self._bot_request("GET", "/subdiff", params=params or None)
        items = data.get("items") if isinstance(data, dict) else None
        return items if isinstance(items, list) else []

    async def vote_subdiff(
        self,
        account_name: str,
        song_id: int,
        difficulty: int,
        subdiff: int,
    ) -> dict[str, Any]:
        data = await self._bot_request(
            "POST",
            "/subdiff/votes",
            json_body={
                "accountName": account_name,
                "songId": int(song_id),
                "difficulty": int(difficulty),
                "subdiff": int(subdiff),
            },
        )
        return data if isinstance(data, dict) else {"ok": True}

    async def get_song(self, song_id: int) -> dict[str, Any] | None:
        songs = await self.fetch_custom_catalog()
        for song in songs:
            if int(song.get("id") or 0) == int(song_id):
                return self._to_search_card(song)
        return None

    async def get_pack(self, pack_id_or_name: str) -> dict[str, Any] | None:
        _ = pack_id_or_name
        return None

    async def latest_packs(self, limit: int = 5) -> list[dict[str, Any]]:
        _ = limit
        return []

    async def search_author(self, name: str, include_wip: bool = False) -> dict[str, Any] | None:
        _ = (name, include_wip)
        return None

    def format_catalog_song(
        self, song: dict[str, Any], level: int | None = None, *, show_charter: bool = True
    ) -> str:
        name = song.get("name") or ""
        artist = song.get("artist") or ""
        bits = diff_level_bits(song)
        lines = [name, artist]
        charter = song_charter(song)
        if show_charter and charter:
            lines.append(f"谱师 {charter}")
        if bits:
            lines.append(" / ".join(bits))
        return "\n".join(lines)

    def format_song_text(self, song: dict[str, Any], *, show_charter: bool = True) -> str:
        name = song.get("name", "")
        artist = song.get("artist", "")
        chart_author = song_charter(song) or (song.get("chart_author") or "")
        pack_name = song.get("pack_name") or ""
        pack_id = song.get("pack_id")
        levels = song.get("levels") or {}
        lines = [name, artist]
        song_id = song.get("id")
        if song_id not in (None, ""):
            lines.append(f"ID {song_id}")
        if show_charter and chart_author:
            lines.append(f"谱师 {chart_author}")
        pack_bit = pack_name
        if pack_id is not None:
            pack_bit = f"{pack_name} ({pack_id})".strip()
        level_bits = []
        level_labels = song.get("levelLabels") or {}
        subdiffs = song.get("subdiffs") or {}
        for key, label in (("b", "B"), ("n", "M"), ("h", "H"), ("sp", "SP")):
            shown = level_labels.get(key)
            if shown:
                level_bits.append(f"{label}{shown}")
                continue
            value = levels.get(key)
            if not value:
                continue
            sub = subdiffs.get(key) or 0
            try:
                sub = int(sub)
            except (TypeError, ValueError):
                sub = 0
            level_bits.append(f"{label}{format_level_label(int(value), sub)}")
        extra = "  ".join(x for x in (pack_bit, " ".join(level_bits)) if x)
        if extra:
            lines.append(extra)
        return "\n".join(lines)

    def format_grouped_search(self, groups: dict[str, list[dict[str, Any]]]) -> str:
        blocks: list[str] = []
        seen: set[str] = set()
        for kind in list(SEARCH_KIND_ORDER) + [k for k in groups if k not in SEARCH_KIND_ORDER]:
            if kind in seen:
                continue
            seen.add(kind)
            hits = groups.get(kind) or []
            if not hits:
                continue
            body = "\n\n".join(
                self.format_song_text(song, show_charter=not hide_charter(kind)) for song in hits
            )
            blocks.append(f"{catalog_kind_label(kind)}：\n{body}")
        return "\n\n".join(blocks)

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

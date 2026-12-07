"""RadioJavan catalog client (cycle 001 §4.1).

A thin aiohttp reader for the public RadioJavan API. Every call is built
from server-side constants — the client never supplies a URL (the only
client input is a numeric song id, a playlist hash, a feed name, or a
search/artist string that the handlers validate first).

Media URLs (`link`, `hq_link`, …) never leave this module: the API JSON
omits them and playback crosses `GET /api/rj/stream/<id>`. Covers are
remembered by song id so `/api/rj/cover/<id>` can proxy the CDN image
without hotlinking.

Failure contract (mirrored by web/rj_api.py):
- upstream 404 (including RadioJavan's HTML 404 page) -> RjNotFound (404)
- upstream 5xx / non-array browse / `success: false` -> RjUnavailable (502)
- connect or read timeout -> RjTimeout (504)
Ever an honest sentence, never an upstream error body.
"""
import asyncio
import json
import time
from logging import getLogger
from urllib.parse import urlsplit

import aiohttp

logger = getLogger(__name__)

RJ_API_BASE = "https://rj-deskcloud.com/api2"
RJ_PROXY = ""

RJ_UA = "harzad-miniapp/1.0"
RJ_CONNECT_TIMEOUT = 10.0
RJ_READ_TIMEOUT = 60.0
RJ_TIMEOUT = aiohttp.ClientTimeout(
    total=None, connect=RJ_CONNECT_TIMEOUT,
    sock_connect=RJ_CONNECT_TIMEOUT, sock_read=RJ_READ_TIMEOUT,
)

# Media lives on RadioJavan's CDN hosts. The allowlist is defence in depth:
# the URL comes from our own detail call, never from the browser, but a
# compromised/malformed payload must not turn the stream proxy into an
# arbitrary-URL fetcher.
RJ_MEDIA_HOSTS = (".rjmda-ircontent.app", ".media-rj.com", ".rjassets.com",
                  ".cloudfront.net")

RJ_FEEDS = ("featured", "trending", "popular")
RJ_MAX_PAGE = 500
RJ_MAX_COVER_MEMORY = 1000
RJ_MEDIA_TTL = 1800          # signed `link` URLs are stable for hours
RJ_MAX_LINK_MEMORY = 500

UNAVAILABLE = "RadioJavan is unavailable right now. Try again."
TIMEOUT = "RadioJavan took too long to answer. Try again."


class RjError(Exception):
    """A RadioJavan failure already translated to the client contract."""

    status = 502
    message = UNAVAILABLE

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class RjNotFound(RjError):
    status = 404
    message = "That RadioJavan item doesn't exist."


class RjUnavailable(RjError):
    status = 502
    message = UNAVAILABLE


class RjTimeout(RjError):
    status = 504
    message = TIMEOUT


# ---------------------------------------------------------------------------
# normalization (§4.1 normalized shapes)
# ---------------------------------------------------------------------------

def _int_or_none(value) -> int | None:
    """followers arrive as an int or `{show, count, …}`; both -> int|null."""
    if isinstance(value, dict):
        value = value.get("count")
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _float_or_none(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _list_or_fail(value) -> list:
    """A consumed group must be a list; a malformed payload is a 502, not
    a silent empty result (an empty 200 would read as "no matches")."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise RjUnavailable()
    return value


def _cover(row: dict) -> str | None:
    for key in ("photo", "photo_thumb", "thumbnail", "photo_240",
                "photo_player"):
        url = row.get(key)
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            return url
    return None


def _song_id(row: dict) -> str:
    """RadioJavan song ids are numeric; a malformed id must not become the
    literal 'None' (that would render a tile whose stream 404s)."""
    raw = row.get("id")
    text = str(raw) if raw is not None else ""
    return text if text.isdigit() else ""


def _owner_name(data: dict) -> str | None:
    owner = data.get("created_by")
    if not owner and isinstance(data.get("owner"), dict):
        owner = data["owner"].get("name")
    return owner if isinstance(owner, str) and owner.strip() else None


def rj_item(row: dict) -> dict:
    """One upstream song row -> RjItem. Media URLs are dropped here."""
    song = row.get("song")
    title = song if isinstance(song, str) and song.strip() else row.get("title")
    return {
        "id": _song_id(row),
        "title": str(title or "").strip(),
        "artist": str(row.get("artist") or "").strip(),
        "album": row.get("album") if isinstance(row.get("album"), str) else None,
        "duration_sec": _float_or_none(row.get("duration")),
        "cover_url": _cover(row),
        "permalink": row.get("permlink") or None,
        "share_url": row.get("share_link") or None,
    }


def rj_artist_lite(row: dict) -> dict:
    return {
        "name": str(row.get("name") or row.get("artist") or "").strip(),
        "photo": _cover(row),
        "followers": _int_or_none(row.get("followers")),
    }


def rj_playlist_lite(row: dict) -> dict:
    """A /search playlist row is `{name, playlist: {...}}`."""
    p = row.get("playlist") if isinstance(row.get("playlist"), dict) else row
    count = p.get("count")
    if count is None:
        count = p.get("items_count")
    owner = p.get("created_by") or row.get("name")
    if not owner and isinstance(p.get("owner"), dict):
        owner = p["owner"].get("name")
    return {
        "id": str(p.get("id") or ""),
        "title": str(p.get("title") or "").strip(),
        "owner": owner or None,
        "count": _int_or_none(count),
        "followers": _int_or_none(p.get("followers")),
        "cover_url": _cover(p),
    }


def _valid_media_url(url: str, hosts: tuple[str, ...]) -> bool:
    if not isinstance(url, str) or not url:
        return False
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    host = parts.hostname.lower()
    return any(host == h.lstrip(".") or host.endswith(h) for h in hosts)


# ---------------------------------------------------------------------------
# client
# ---------------------------------------------------------------------------

class RjClient:
    """One client (and one aiohttp session) per application instance.

    `base` and `media_hosts` are injected so each test app points at its own
    fake upstream — module settings are never re-imported.
    """

    def __init__(self, base: str = RJ_API_BASE, proxy: str = "",
                 timeout: aiohttp.ClientTimeout | None = None,
                 media_hosts: tuple[str, ...] = RJ_MEDIA_HOSTS):
        self.base = (base or RJ_API_BASE).rstrip("/")
        self.proxy = proxy or None
        self.timeout = timeout or RJ_TIMEOUT
        self.media_hosts = tuple(media_hosts)
        self._session: aiohttp.ClientSession | None = None
        self._covers: dict[str, str] = {}
        # id -> (link, monotonic fetch time). Browser seeking issues many
        # Range requests; each must not cost a fresh upstream /mp3 call.
        self._links: dict[str, tuple[str, float]] = {}

    # -- plumbing ----------------------------------------------------------
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Accept": "application/json", "User-Agent": RJ_UA},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _get(self, path: str, params: dict) -> object:
        session = self.session()
        try:
            async with session.get(
                self.base + path, params=params, proxy=self.proxy,
                timeout=self.timeout,
            ) as resp:
                if resp.status == 404:
                    raise RjNotFound()
                if resp.status >= 400:
                    logger.warning("RadioJavan %s answered %s", path, resp.status)
                    raise RjUnavailable()
                text = await resp.text()
        except asyncio.TimeoutError:
            raise RjTimeout()
        except aiohttp.ClientError:
            logger.warning("RadioJavan %s unreachable", path, exc_info=True)
            raise RjUnavailable()
        try:
            data = json.loads(text)
        except ValueError:
            # RadioJavan's HTML 404 page, or a WAF challenge page
            logger.warning("RadioJavan %s returned non-JSON", path)
            raise RjUnavailable()
        if isinstance(data, dict) and data.get("success") is False:
            raise RjUnavailable()
        return data

    def _remember(self, items: list[dict]) -> None:
        for item in items:
            cover = item.get("cover_url")
            if item.get("id") and cover:
                self._covers[item["id"]] = cover
        self._trim_covers()

    def _remember_art(self, key: str, url: str | None) -> None:
        if url:
            self._covers[key] = url
            self._trim_covers()

    def _trim_covers(self) -> None:
        if len(self._covers) > RJ_MAX_COVER_MEMORY:
            for key in list(self._covers)[:len(self._covers) - RJ_MAX_COVER_MEMORY]:
                self._covers.pop(key, None)

    # -- catalog -----------------------------------------------------------
    async def browse(self, feed: str, page: int) -> dict:
        data = await self._get("/mp3s",
                               {"url": "mp3s", "type": feed, "page": page})
        if not isinstance(data, list):
            raise RjUnavailable()
        items = [rj_item(row) for row in data if isinstance(row, dict)]
        items = [i for i in items if i["id"] and i["title"]]
        self._remember(items)
        return {"feed": feed, "page": page, "items": items}

    async def search(self, query: str) -> dict:
        data = await self._get("/search", {"query": query})
        if not isinstance(data, dict):
            raise RjUnavailable()
        songs_raw = _list_or_fail(data.get("mp3s"))
        artists_raw = _list_or_fail(data.get("artists") or
                                    data.get("all_artists"))
        playlists_raw = _list_or_fail(data.get("playlists"))
        songs = [rj_item(r) for r in songs_raw if isinstance(r, dict)][:20]
        artists = [rj_artist_lite(r) for r in artists_raw
                   if isinstance(r, dict)][:10]
        playlists = [rj_playlist_lite(r) for r in playlists_raw
                     if isinstance(r, dict)][:10]
        songs = [s for s in songs if s["id"] and s["title"]]
        artists = [a for a in artists if a["name"]]
        playlists = [p for p in playlists if p["id"] and p["title"]]
        self._remember(songs)
        for artist in artists:
            self._remember_art("artist:" + artist["name"], artist["photo"])
        for playlist in playlists:
            self._remember_art("playlist:" + playlist["id"],
                               playlist["cover_url"])
        return {"query": query, "songs": songs,
                "artists": artists, "playlists": playlists}

    async def song(self, song_id: str) -> dict:
        data = await self._get("/mp3", {"id": song_id})
        if not isinstance(data, dict) or _int_or_none(data.get("id")) is None:
            raise RjNotFound()
        item = rj_item(data)
        if not item["title"]:
            raise RjNotFound()
        self._remember([item])
        lyric = data.get("lyric")
        return {"item": item,
                "lyric": lyric if isinstance(lyric, str) and lyric.strip() else None}

    async def artist(self, name: str) -> dict:
        data = await self._get("/artist", {"query": name})
        if not isinstance(data, dict) or not (data.get("artist") or data.get("query")):
            raise RjNotFound()
        songs = [rj_item(r) for r in _list_or_fail(data.get("mp3s"))
                 if isinstance(r, dict)]
        songs = [s for s in songs if s["id"] and s["title"]]
        self._remember(songs)
        followers = _int_or_none(data.get("followers"))
        photo = _cover(data)
        self._remember_art("artist:" + name, photo)
        return {
            "name": str(data.get("artist") or data.get("query") or name),
            "photo": photo,
            "followers": followers,
            "songs": songs,
        }

    async def playlist(self, playlist_id: str) -> dict:
        data = await self._get("/mp3_playlist_with_items", {"id": playlist_id})
        if not isinstance(data, dict) or not data.get("id"):
            raise RjNotFound()
        items = [rj_item(r) for r in _list_or_fail(data.get("items"))
                 if isinstance(r, dict)]
        items = [i for i in items if i["id"] and i["title"]]
        self._remember(items)
        count = _int_or_none(data.get("count"))
        if count is None:
            count = _int_or_none(data.get("items_count")) or len(items)
        cover = _cover(data)
        self._remember_art("playlist:" + playlist_id, cover)
        return {
            "id": str(data.get("id")),
            "title": str(data.get("title") or "").strip(),
            "owner": _owner_name(data),
            "count": count,
            "followers": _int_or_none(data.get("followers")),
            "cover_url": cover,
            "items": items,
        }

    # -- media / covers ----------------------------------------------------
    async def media_url(self, song_id: str, *, refresh: bool = False) -> str:
        """The row's mp3 `link` (never hq_link/lq_link). Server-side only.

        Cached for RJ_MEDIA_TTL so seeking does not re-resolve per Range
        request; `refresh=True` (the 403/410 retry) bypasses the cache."""
        if not refresh:
            hit = self._links.get(song_id)
            if hit and time.monotonic() - hit[1] < RJ_MEDIA_TTL:
                return hit[0]
        data = await self._get("/mp3", {"id": song_id})
        if not isinstance(data, dict):
            raise RjNotFound()
        link = data.get("link")
        if not _valid_media_url(link, self.media_hosts):
            logger.warning("RadioJavan song %s carried no playable mp3 link", song_id)
            raise RjUnavailable()
        self._links.pop(song_id, None)
        self._links[song_id] = (link, time.monotonic())
        if len(self._links) > RJ_MAX_LINK_MEMORY:
            oldest = sorted(self._links.items(), key=lambda kv: kv[1][1])
            for key, _ in oldest[:len(oldest) - RJ_MAX_LINK_MEMORY + 100]:
                self._links.pop(key, None)
        return link

    async def cover_url(self, song_id: str) -> str | None:
        known = self._covers.get(song_id)
        if known:
            return known
        data = await self._get("/mp3", {"id": song_id})
        if not isinstance(data, dict):
            raise RjNotFound()
        item = rj_item(data)
        if not item["id"]:
            raise RjNotFound()
        self._remember([item])
        return item["cover_url"]

    async def artist_cover(self, name: str) -> str | None:
        known = self._covers.get("artist:" + name)
        if known:
            return known
        data = await self._get("/artist", {"query": name})
        if not isinstance(data, dict):
            raise RjNotFound()
        photo = _cover(data)
        self._remember_art("artist:" + name, photo)
        return photo

    async def playlist_cover(self, playlist_id: str) -> str | None:
        known = self._covers.get("playlist:" + playlist_id)
        if known:
            return known
        data = await self._get("/mp3_playlist_with_items",
                               {"id": playlist_id})
        if not isinstance(data, dict):
            raise RjNotFound()
        cover = _cover(data)
        self._remember_art("playlist:" + playlist_id, cover)
        return cover

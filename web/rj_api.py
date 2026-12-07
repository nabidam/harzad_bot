"""RadioJavan HTTP surface — the /api/rj/* routes (cycle 001 §4).

Auth model (§4.2):
- browse / search / artist / playlist / song / cover: anonymous-capable
  public catalog; `song` adds the per-user `saved` flag when initData is
  present and never leaks another user's state.
- stream / save: initData mandatory (the library's `_auth_required`).

Every id/name/timeout comes through the validators below before the client
builds an upstream URL — the browser never supplies a URL, so there is no
SSRF surface. The core app helpers (`_auth_required`, cover cache) live in
web.app; they are imported lazily inside handlers to keep the module graph
a DAG (web.app imports this module at create_app time).
"""
import asyncio
import hashlib
import os
import re
import time
import uuid
from logging import getLogger

import aiohttp
from aiohttp import web

from utils import library as mlib
from web.rj_client import (
    RJ_FEEDS,
    RJ_MAX_PAGE,
    TIMEOUT as RJ_TIMEOUT_MESSAGE,
    RjClient,
    RjError,
    _valid_media_url as valid_media_url,
)
from web.rj_save import save_rj_song

logger = getLogger(__name__)

SONG_ID_RE = re.compile(r"^\d{1,12}$")
PLAYLIST_ID_RE = re.compile(r"^[0-9a-f]{6,32}$")
MAX_QUERY = 100
MAX_ARTIST_NAME = 120
CHUNK_SIZE = 1 << 20
SAVE_TIMEOUT = 240  # a hung send must not hold the per-user save lock


def _core():
    """The core app module, imported lazily (see module docstring)."""
    from web import app as core
    return core


def _fail(exc: RjError) -> web.Response:
    """One RjError -> its JSON contract. Upstream bodies never pass through."""
    return web.json_response({"error": exc.message}, status=exc.status)


def _bad(message: str) -> web.Response:
    return web.json_response({"error": message}, status=400)


def _client(request: web.Request) -> RjClient:
    return request.app["rj"]


def _song_covers(items) -> None:
    """Rewrite every song row's cover to OUR proxy path in place.

    The catalog JSON must never carry a hotlinkable CDN URL (§4.2); the
    proxy resolves the real `photo` URL server-side from the song id."""
    for item in items:
        if item.get("cover_url"):
            item["cover_url"] = "/api/rj/cover/" + str(item["id"])


# ---------------------------------------------------------------------------
# browse
# ---------------------------------------------------------------------------

async def handle_rj_browse(request: web.Request):
    """GET /api/rj/browse?feed=<featured|trending|popular>&page=<n>"""
    q = request.rel_url.query
    feed = q.get("feed", "trending")
    if feed not in RJ_FEEDS:
        return _bad("Unknown feed.")
    raw_page = q.get("page", "1")
    try:
        page = int(raw_page)
    except (TypeError, ValueError):
        return _bad("Bad page.")
    if page < 1 or page > RJ_MAX_PAGE:
        return _bad("Bad page.")
    try:
        data = await _client(request).browse(feed, page)
    except RjError as exc:
        return _fail(exc)
    _song_covers(data["items"])
    return web.json_response(data)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------

async def handle_rj_search(request: web.Request):
    """GET /api/rj/search?q=<text> — grouped songs, artists, playlists."""
    query = (request.rel_url.query.get("q") or "").strip()
    if not query:
        return _bad("Type a song, artist, or playlist name.")
    if len(query) > MAX_QUERY:
        return _bad("That search is too long.")
    try:
        data = await _client(request).search(query)
    except RjError as exc:
        return _fail(exc)
    # every song cover and artist/playlist art crosses our proxy — the
    # client never hotlinks the RadioJavan CDN (§4.2).
    _song_covers(data.get("songs", []))
    for artist in data.get("artists", []):
        if artist.get("photo"):
            artist["photo"] = _art_url("artist", artist["name"])
    for playlist in data.get("playlists", []):
        if playlist.get("cover_url"):
            playlist["cover_url"] = _art_url("playlist", playlist["id"])
    return web.json_response(data)


# ---------------------------------------------------------------------------
# artist + playlist pages
# ---------------------------------------------------------------------------

async def handle_rj_artist(request: web.Request):
    """GET /api/rj/artist?name=<name> — hero + the artist's songs (R5)."""
    name = (request.rel_url.query.get("name") or "").strip()
    if not name:
        return _bad("Name an artist.")
    if len(name) > MAX_ARTIST_NAME:
        return _bad("That artist name is too long.")
    try:
        data = await _client(request).artist(name)
    except RjError as exc:
        return _fail(exc)
    _song_covers(data.get("songs", []))
    if data.get("photo"):
        data["photo"] = _art_url("artist", data["name"])
    return web.json_response(data)


async def handle_rj_playlist(request: web.Request):
    """GET /api/rj/playlist/<id> — the ordered public track list (R6)."""
    playlist_id = request.match_info["id"]
    if not PLAYLIST_ID_RE.fullmatch(playlist_id):
        return _bad("Bad playlist id.")
    try:
        data = await _client(request).playlist(playlist_id)
    except RjError as exc:
        return _fail(exc)
    _song_covers(data.get("items", []))
    if data.get("cover_url"):
        data["cover_url"] = _art_url("playlist", playlist_id)
    return web.json_response(data)


# ---------------------------------------------------------------------------
# song detail + save jobs
# ---------------------------------------------------------------------------

async def handle_rj_song(request: web.Request):
    """GET /api/rj/song/<id> — {item, saved, lyric?}.

    Anonymous-capable: with a valid initData `saved` reflects that user's
    library row; without one it is false. A present-but-invalid initData
    is still a 401 (never silently anonymous)."""
    core = _core()
    song_id = request.match_info["id"]
    if not SONG_ID_RE.fullmatch(song_id):
        return _bad("Bad song id.")
    try:
        user = await core._auth(request)
    except core.Unauthorized:
        return web.json_response({"error": "Unauthorized."}, status=401)
    try:
        detail = await _client(request).song(song_id)
    except RjError as exc:
        return _fail(exc)
    saved = False
    if user is not None:
        row = await mlib.get_library_track(user["id"], "rj:" + song_id)
        saved = row is not None
    _song_covers([detail["item"]])
    return web.json_response({"item": detail["item"], "saved": saved,
                              "lyric": detail["lyric"]})


def _prune_saves(jobs: dict) -> None:
    """Drop terminal save jobs after an hour (bounded job table, §4.2)."""
    stale = [jid for jid, job in jobs.items()
             if job["state"] in ("done", "error")
             and time.time() - job["created"] > 3600]
    for jid in stale:
        jobs.pop(jid, None)


async def _run_save(app: web.Application, job: dict) -> None:
    """Drive one save to a terminal state; the entry stays pollable until
    pruned, but is never 'active' again (the finally guarantees that even
    a crash cannot block the user's next save)."""
    try:
        # a hung send must not hold the per-user save lock forever
        result = await asyncio.wait_for(
            save_rj_song(app["bot"], job["user_id"], job["song_id"],
                         api=app["rj"], status=job),
            timeout=SAVE_TIMEOUT)
        job["state"] = result["state"]
        job["track_key"] = result["track_key"]
        job["error"] = result["error"]
    except asyncio.TimeoutError:
        logger.warning("RJ save timed out for %s", job["song_id"])
        job["state"] = "error"
        job["error"] = "This save took too long. Try again."
    except Exception:
        logger.exception("RJ save task crashed")
        job["state"] = "error"
        job["error"] = "This save failed. Try again."
    finally:
        if job["state"] not in ("done", "error"):
            job["state"] = "error"
            job["error"] = "This save failed. Try again."
        # §4.2: the entry stays pollable for an hour, then goes away even
        # if no one posts another save (bounded table)
        try:
            asyncio.get_running_loop().call_later(
                3600, app["rj_saves"].pop, job["id"], None)
        except RuntimeError:
            pass


async def handle_rj_save(request: web.Request):
    """POST /api/rj/save {id} -> 202 {job_id}. One active save per user."""
    core = _core()
    try:
        user = await core._auth_required(request)
    except core.Unauthorized:
        return web.json_response({"error": "Unauthorized."}, status=401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return _bad("Bad request.")
    song_id = str(body.get("id") or "")
    if not SONG_ID_RE.fullmatch(song_id):
        return _bad("Bad song id.")

    jobs = request.app["rj_saves"]
    _prune_saves(jobs)
    active = [j for j in jobs.values()
              if j["user_id"] == user["id"]
              and j["state"] not in ("done", "error")]
    if active:
        return web.json_response(
            {"error": "Already saving one — wait for it to finish."},
            status=409)

    job = {
        "id": uuid.uuid4().hex,
        "user_id": user["id"],
        "song_id": song_id,
        "state": "downloading",
        "track_key": None,
        "error": None,
        "created": time.time(),
    }
    jobs[job["id"]] = job
    job["task"] = asyncio.get_running_loop().create_task(
        _run_save(request.app, job))
    return web.json_response({"job_id": job["id"]}, status=202)


async def handle_rj_save_status(request: web.Request):
    """GET /api/rj/save/<job>?initData=... — the owner polls their save."""
    core = _core()
    try:
        user = await core._auth_required(request)
    except core.Unauthorized:
        return web.json_response({"error": "Unauthorized."}, status=401)
    job = request.app["rj_saves"].get(request.match_info["job"])
    if job is None:
        return web.json_response({"error": "Unknown save."}, status=404)
    if job["user_id"] != user["id"]:
        return web.json_response({"error": "This save belongs to someone "
                                           "else."}, status=403)
    return web.json_response({
        "state": job["state"],
        "track_key": job["track_key"],
        "error": job["error"],
    })


# ---------------------------------------------------------------------------
# stream (Range proxy)
# ---------------------------------------------------------------------------

async def _open_media(client: RjClient, url: str,
                      range_header: str | None) -> aiohttp.ClientResponse:
    headers = {"Accept": "*/*"}
    if range_header:
        headers["Range"] = range_header
    # no redirects: the host allowlist checked media_url, and a redirect
    # could leave it for an internal address
    return await client.session().get(
        url, headers=headers, proxy=client.proxy, timeout=client.timeout,
        allow_redirects=False)


async def handle_rj_stream(request: web.Request):
    """GET /api/rj/stream/<id>?initData=... — playback with Range
    pass-through. The source is the row's mp3 `link`, resolved server-side
    and re-resolved once if the CDN answers 403/410 (signed URLs expire)."""
    core = _core()
    try:
        await core._auth_required(request)
    except core.Unauthorized:
        return web.json_response({"error": "Unauthorized."}, status=401)
    song_id = request.match_info["id"]
    if not SONG_ID_RE.fullmatch(song_id):
        return _bad("Bad song id.")
    client = _client(request)
    try:
        media_url = await client.media_url(song_id)
    except RjError as exc:
        return _fail(exc)

    range_header = request.headers.get("Range")
    upstream = None
    try:
        for attempt in (0, 1):
            try:
                upstream = await _open_media(client, media_url, range_header)
            except asyncio.TimeoutError:
                return web.json_response(
                    {"error": RJ_TIMEOUT_MESSAGE}, status=504)
            except aiohttp.ClientError:
                logger.warning("RJ media fetch failed")
                return web.json_response(
                    {"error": "RadioJavan is unavailable right now. Try again."},
                    status=502)
            if upstream.status not in (403, 410) or attempt:
                break
            upstream.release()
            try:
                media_url = await client.media_url(song_id, refresh=True)
            except RjError as exc:
                return _fail(exc)

        if upstream.status == 416:
            headers = {}
            content_range = upstream.headers.get("Content-Range")
            if content_range:
                headers["Content-Range"] = content_range
            return web.Response(status=416, headers=headers)
        if upstream.status not in (200, 206):
            logger.warning("RJ media answered %s", upstream.status)
            return web.json_response(
                {"error": "RadioJavan is unavailable right now. Try again."},
                status=502)
        ctype = (upstream.headers.get("Content-Type") or "").split(";")[0]
        ctype = ctype.strip().lower()
        if ctype and not (ctype.startswith("audio/")
                          or ctype.endswith("octet-stream")):
            logger.warning("RJ media served %s, not audio", ctype)
            return web.json_response(
                {"error": "RadioJavan is unavailable right now. Try again."},
                status=502)

        resp = web.StreamResponse(
            status=upstream.status,
            headers={
                "Content-Type": "audio/mpeg",
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=3600",
            },
        )
        content_length = upstream.headers.get("Content-Length")
        if content_length:
            resp.headers["Content-Length"] = content_length
        content_range = upstream.headers.get("Content-Range")
        if content_range:
            resp.headers["Content-Range"] = content_range
        await resp.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(CHUNK_SIZE):
                await resp.write(chunk)
            await resp.write_eof()
        except (asyncio.TimeoutError, aiohttp.ClientError):
            # headers are already committed: no honest 5xx is possible.
            # Close the client connection so the player fails fast and can
            # fall back, instead of hanging on a stalled CDN body.
            logger.warning("RJ media body failed mid-stream")
            resp.force_close()
        return resp
    finally:
        if upstream is not None:
            upstream.release()


# ---------------------------------------------------------------------------
# covers
# ---------------------------------------------------------------------------

def _rj_cover_path(cover_url: str):
    digest = hashlib.sha1(cover_url.encode()).hexdigest()[:20]
    return _core().COVER_DIR / f"rj-{digest}.jpg"


def _art_url(kind: str, key: str) -> str:
    from urllib.parse import quote
    return f"/api/rj/art/{kind}/{quote(str(key), safe='')}"


async def _serve_cover(request: web.Request, client: RjClient,
                       cover_url: str | None) -> web.Response:
    """Proxy + cache one catalog image (shared by songs/artists/playlists)."""
    core = _core()
    if not cover_url:
        return web.json_response(
            {"error": "Cover image is unavailable right now."}, status=404)
    if not valid_media_url(cover_url, client.media_hosts):
        logger.warning("RJ cover URL is outside the media hosts")
        return web.json_response(
            {"error": "Cover image is unavailable right now."}, status=502)

    headers = {"Cache-Control": "public, max-age=3600"}
    path = _rj_cover_path(cover_url)
    if path.is_file():
        return web.FileResponse(path, headers=headers)
    data = await asyncio.to_thread(
        core._fetch_cover_image, cover_url, client.proxy)
    if data is None:
        return web.json_response(
            {"error": "Cover image is unavailable right now."}, status=502)
    try:
        core.COVER_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # a concurrent reader never sees a partial JPEG
    except OSError:
        logger.warning("could not write the RJ cover cache", exc_info=True)
    else:
        core._evict_covers()
    return web.Response(body=data, content_type="image/jpeg", headers=headers)


async def handle_rj_cover(request: web.Request):
    """GET /api/rj/cover/<id> — the catalog cover, proxied + cached.

    The id is validated; the URL is the client's remembered `photo` (or a
    fresh detail call on a miss). Auth is optional (public art); a dead CDN
    degrades to the SPA's letter tile."""
    song_id = request.match_info["id"]
    if not SONG_ID_RE.fullmatch(song_id):
        return _bad("Bad song id.")
    client = _client(request)
    try:
        cover_url = await client.cover_url(song_id)
    except RjError as exc:
        return _fail(exc)
    return await _serve_cover(request, client, cover_url)


async def handle_rj_art(request: web.Request):
    """GET /api/rj/art/<artist|playlist>/<key> — artist/playlist artwork.

    Artist names and playlist hashes are validated first; the URL is
    resolved server-side from our own catalog calls."""
    kind = request.match_info["kind"]
    key = request.match_info["key"]
    client = _client(request)
    try:
        if kind == "artist":
            name = key.strip()
            if not name or len(name) > MAX_ARTIST_NAME:
                return _bad("Bad artist name.")
            cover_url = await client.artist_cover(name)
        elif kind == "playlist":
            if not PLAYLIST_ID_RE.fullmatch(key):
                return _bad("Bad playlist id.")
            cover_url = await client.playlist_cover(key)
        else:
            return web.json_response({"error": "Unknown artwork."}, status=404)
    except RjError as exc:
        return _fail(exc)
    return await _serve_cover(request, client, cover_url)


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------

def add_routes(app: web.Application) -> None:
    app.router.add_get("/api/rj/browse", handle_rj_browse)
    app.router.add_get("/api/rj/search", handle_rj_search)
    app.router.add_get("/api/rj/song/{id}", handle_rj_song)
    app.router.add_get("/api/rj/artist", handle_rj_artist)
    app.router.add_get("/api/rj/playlist/{id}", handle_rj_playlist)
    app.router.add_post("/api/rj/save", handle_rj_save)
    app.router.add_get("/api/rj/save/{job}", handle_rj_save_status)
    app.router.add_get("/api/rj/stream/{id}", handle_rj_stream)
    app.router.add_get("/api/rj/cover/{id}", handle_rj_cover)
    app.router.add_get("/api/rj/art/{kind}/{key}", handle_rj_art)

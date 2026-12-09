"""#30 RadioJavan integration (cycle 001).

Drives the real aiohttp app against a fake RadioJavan upstream: the fake
serves the committed 2026-12-07 capture shapes from tests/fixtures/rj/ with
its own origin spliced into the media/cover URLs, so nothing here touches
the network. The real API is only exercised by @pytest.mark.live canaries.

U1 scope: browse -> Range stream (+ covers). The kernel e2e grows here as
later units land save/library playback.
"""
import asyncio
import json
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest
from aiohttp import ClientTimeout, web
from aiohttp.test_utils import TestClient, TestServer
from sqlalchemy import text

import cruds.library as cruds
import utils.decorators as decorators
import web.app as webapp
import web.rj_save as rj_save
from connectors.db import SessionLocal
from models.track import Track
from tests.conftest import make_init_data, user_params
from web.rj_client import UNAVAILABLE, rj_artist_lite, rj_item

ROOT = Path(__file__).resolve().parent
FIXTURES = ROOT / "fixtures" / "rj"
SMALL_MP3 = ROOT / "fixtures" / "small.mp3"

VALID_INIT = make_init_data(user_params(user_id=424242424))


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _splice(obj, origin: str):
    """Point every media/cover URL in a captured payload at the fake.

    Media keys stay DISTINCT so a test can prove the stream uses the row's
    mp3 `link` and never hq_link/lq_link."""
    if isinstance(obj, list):
        return [_splice(v, origin) for v in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for key, value in obj.items():
        if key == "link":
            out[key] = origin + "/media/mp3.mp3"
        elif key in ("hq_link", "lq_link"):
            out[key] = origin + "/media/" + key.split("_")[0] + ".m4a"
        elif key in ("hls_link", "lq_hls", "hq_hls"):
            out[key] = origin + "/media/stream.m3u8"
        elif key in ("photo", "thumbnail", "photo_240", "photo_player",
                     "background", "photo_thumb"):
            out[key] = origin + "/media/cover.jpg"
        else:
            out[key] = _splice(value, origin)
    return out


# ---------------------------------------------------------------------------
# fake upstream
# ---------------------------------------------------------------------------

def make_rj_app(media_hits: dict, song_hits: dict) -> web.Application:
    app = web.Application()

    async def browse(request: web.Request):
        page = request.query.get("page", "1")
        if page == "77":  # a page value whose fetch stalls past the timeout
            await asyncio.sleep(1.0)
        if page == "88":
            return web.Response(status=500, text="<html>boom</html>")
        if page == "99":
            return web.json_response({"unexpected": True})
        if page == "66":
            return web.json_response({"success": False, "error": "nope"})
        if page == "55":
            return web.Response(status=200, text="<html>waf</html>",
                                content_type="text/html")
        feed = request.query.get("type", "trending")
        payload = fixture(f"browse_{feed}.json")
        return web.json_response(_splice(payload, str(request.url.origin())))

    async def search(request: web.Request):
        q = request.query.get("query", "")
        if q == "nomatch":
            return web.json_response(
                {"query": q, "mp3s": [], "artists": [], "playlists": []})
        if q == "badgroups":
            return web.json_response({"query": q, "mp3s": "nope"})
        return web.json_response(
            _splice(fixture("search_sasy.json"), str(request.url.origin())))

    async def song(request: web.Request):
        song_id = request.query.get("id")
        song_hits[song_id] = song_hits.get(song_id, 0) + 1
        row = _splice(fixture("song_160886.json"), str(request.url.origin()))
        if song_id == "160887":  # signed URL that expires: 403 then 206
            row["id"] = 160887
            row["link"] = str(request.url.origin()) + "/media/flaky.mp3"
            return web.json_response(row)
        if song_id == "160888":  # headers, then a stalled body
            row["id"] = 160888
            row["link"] = str(request.url.origin()) + "/media/stall.mp3"
            return web.json_response(row)
        if song_id == "160889":  # always 403 -> honest 502 after one retry
            row["id"] = 160889
            row["link"] = str(request.url.origin()) + "/media/flaky2.mp3"
            return web.json_response(row)
        if song_id != "160886":
            return web.Response(
                status=404, text="<html>RadioJavan 404</html>",
                content_type="text/html")
        return web.json_response(row)

    async def artist(request: web.Request):
        if request.query.get("query") == "Nobody":
            return web.Response(status=404, text="not found")
        return web.json_response(
            _splice(fixture("artist_sasy.json"), str(request.url.origin())))

    async def playlist(request: web.Request):
        if request.query.get("id") != "fa1b2a5c347f":
            return web.Response(status=404, text="not found")
        return web.json_response(
            _splice(fixture("playlist_best_of_sasy.json"),
                    str(request.url.origin())))

    async def _media(request: web.Request):
        name = request.match_info["name"]
        media_hits[name] = media_hits.get(name, 0) + 1
        if name == "flaky2.mp3":
            return web.Response(status=403)
        if name == "flaky.mp3" and media_hits[name] == 1:
            return web.Response(status=403)
        if name == "stall.mp3":
            total = SMALL_MP3.stat().st_size
            stalled = web.StreamResponse(
                status=206,
                headers={"Content-Type": "audio/mpeg",
                         "Content-Range": f"bytes 0-63/{total}"})
            await stalled.prepare(request)
            await stalled.write(SMALL_MP3.read_bytes()[:5])
            await asyncio.sleep(1.0)
            return stalled
        data = (FIXTURES / "cover.png").read_bytes() if name == "cover.jpg" \
            else SMALL_MP3.read_bytes()
        rng = request.headers.get("Range")
        if rng:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
            if not m:
                return web.Response(status=400)
            total = len(data)
            start = int(m.group(1) or 0)
            end = int(m.group(2)) if m.group(2) else total - 1
            if start >= total:
                return web.Response(
                    status=416, headers={"Content-Range": f"bytes */{total}"})
            end = min(end, total - 1)
            body = data[start:end + 1]
            return web.Response(
                body=body, status=206,
                headers={"Content-Range": f"bytes {start}-{end}/{total}",
                         "Content-Type": "audio/mpeg"})
        return web.Response(body=data, content_type="audio/mpeg")

    app.router.add_get("/api2/mp3s", browse)
    app.router.add_get("/api2/search", search)
    app.router.add_get("/api2/mp3", song)
    app.router.add_get("/api2/artist", artist)
    app.router.add_get("/api2/mp3_playlist_with_items", playlist)
    app.router.add_get("/media/{name}", _media)
    return app


@pytest.fixture
async def rj(tmp_path, monkeypatch):
    """fake RadioJavan + the real Harzad app pointed at it."""
    media_hits: dict = {}
    song_hits: dict = {}
    upstream = TestServer(make_rj_app(media_hits, song_hits))
    await upstream.start_server()
    origin = str(upstream.make_url("/")).rstrip("/")

    bot = AsyncMock()
    app = webapp.create_app(
        bot, base_url="https://app.test",
        rj_base=origin + "/api2",
        rj_media_hosts=("127.0.0.1",),
    )
    # keep the cover cache out of the repo's assets dir
    monkeypatch.setattr(webapp, "COVER_DIR", tmp_path / "covers")
    # the save staging folder is this test's tmp dir (the repo .env may
    # point at a machine-local path)
    monkeypatch.setattr(rj_save, "DOWNLOAD_MP3_PATH", str(tmp_path / "staging"))

    client = TestClient(TestServer(app))
    await client.start_server()
    yield SimpleNamespace(
        client=client, app=app, bot=bot, origin=origin, media_hits=media_hits,
        song_hits=song_hits)
    await client.close()
    await upstream.close()


# ---------------------------------------------------------------------------
# R1 — browse
# ---------------------------------------------------------------------------

async def test_browse_trending_returns_normalized_items(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending&page=1")
    assert r.status == 200
    data = await r.json()
    assert data["feed"] == "trending" and data["page"] == 1
    items = data["items"]
    assert len(items) == 6
    first = items[0]
    assert first["id"] == "160886"
    assert first["title"] == "Zakaria"
    assert first["artist"] == "Sasy"
    # the client never hotlinks the CDN: every song cover crosses our proxy
    assert first["cover_url"] == "/api/rj/cover/160886"
    assert first["duration_sec"] == pytest.approx(266.616)
    assert isinstance(first["duration_sec"], float)

    # R1: upstream order is preserved
    raw = fixture("browse_trending.json")
    assert [str(row["id"]) for row in raw] == [i["id"] for i in items]
    # R1: every row carries the required fields (non-empty)
    assert all(
        i["id"] and i["title"] and i["artist"] and i["cover_url"]
        for i in items
    )


async def test_browse_never_leaks_media_urls(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending")
    text = await r.text()
    for key in ('"link"', '"hq_link"', '"lq_link"', '"hls_link"'):
        assert key not in text
    # no upstream URL of any kind (covers cross our proxy too)
    assert rj.origin not in text


@pytest.mark.parametrize("query", [
    "feed=../../x",
    "feed=nope",
    "page=0",
    "page=99999",
    "page=-1",
    "page=x",
])
async def test_browse_rejects_hostile_input(rj, query):
    r = await rj.client.get("/api/rj/browse?" + query)
    assert r.status == 400
    assert "error" in await r.json()


# ---------------------------------------------------------------------------
# R2 — grouped search
# ---------------------------------------------------------------------------

async def test_search_returns_grouped_results(rj):
    r = await rj.client.get("/api/rj/search?q=Sasy")
    assert r.status == 200
    data = await r.json()
    assert data["query"] == "Sasy"
    assert len(data["songs"]) == 5
    song = data["songs"][0]
    assert song["id"] and song["title"] and song["artist"]
    assert data["artists"][0]["name"] == "Sasy"
    assert data["artists"][0]["photo"] == "/api/rj/art/artist/Sasy"
    playlist = data["playlists"][0]
    assert playlist["id"] == "fa1b2a5c347f"
    assert playlist["title"] == "Best of Sasy"
    assert playlist["count"] == 32
    assert playlist["owner"] == "By Radio Javan"
    assert playlist["cover_url"] == "/api/rj/art/playlist/fa1b2a5c347f"


async def test_search_never_leaks_media_urls(rj):
    r = await rj.client.get("/api/rj/search?q=Sasy")
    text = await r.text()
    for key in ('"link"', '"hq_link"', '"lq_link"', '"hls_link"',
                "/media/mp3.mp3", "/media/hq.m4a", "/media/lq.m4a"):
        assert key not in text
    assert rj.origin not in text


async def test_search_no_matches_is_empty_groups(rj):
    r = await rj.client.get("/api/rj/search?q=nomatch")
    assert r.status == 200
    data = await r.json()
    assert data["songs"] == [] and data["artists"] == [] \
        and data["playlists"] == []


async def test_search_blank_query_is_400(rj):
    for url in ("/api/rj/search", "/api/rj/search?q=", "/api/rj/search?q=%20%20"):
        r = await rj.client.get(url)
        assert r.status == 400


async def test_search_overlong_query_is_400(rj):
    r = await rj.client.get("/api/rj/search?q=" + "a" * 101)
    assert r.status == 400


async def test_search_malformed_group_is_502(rj):
    r = await rj.client.get("/api/rj/search?q=badgroups")
    assert r.status == 502


async def test_artist_and_playlist_art_cross_the_proxy(rj):
    await rj.client.get("/api/rj/search?q=Sasy")
    r = await rj.client.get("/api/rj/art/artist/Sasy")
    assert r.status == 200
    assert r.headers["Content-Type"] == "image/jpeg"
    r = await rj.client.get("/api/rj/art/playlist/fa1b2a5c347f")
    assert r.status == 200
    assert r.headers["Content-Type"] == "image/jpeg"


async def test_art_hostile_input(rj):
    assert (await rj.client.get("/api/rj/art/album/x")).status == 404
    assert (await rj.client.get(
        "/api/rj/art/playlist/..%2Fetc")).status in (400, 404)
    assert (await rj.client.get(
        "/api/rj/art/artist/" + "a" * 200)).status == 400


# ---------------------------------------------------------------------------
# R3 — Range streaming
# ---------------------------------------------------------------------------

async def _stream(client, song_id="160886", headers=None):
    return await client.get(
        f"/api/rj/stream/{song_id}?initData={quote(VALID_INIT, safe='')}",
        headers=headers)


async def test_stream_requires_init_data(rj):
    r = await rj.client.get("/api/rj/stream/160886")
    assert r.status == 401


async def test_stream_range_returns_exact_slice(rj):
    size = SMALL_MP3.stat().st_size
    r = await _stream(rj.client, headers={"Range": "bytes=1024-2047"})
    assert r.status == 206
    assert r.headers["Content-Type"] == "audio/mpeg"
    assert r.headers["Content-Length"] == "1024"
    assert r.headers["Content-Range"] == f"bytes 1024-2047/{size}"
    body = await r.read()
    assert len(body) == 1024
    assert body == SMALL_MP3.read_bytes()[1024:2048]
    # R3: the row's mp3 `link` is the source — never hq_link/lq_link
    assert rj.media_hits.get("mp3.mp3", 0) >= 1
    assert "hq.m4a" not in rj.media_hits
    assert "lq.m4a" not in rj.media_hits


async def test_stream_open_range_and_full(rj):
    size = SMALL_MP3.stat().st_size
    r = await _stream(rj.client, headers={"Range": "bytes=0-"})
    assert r.status == 206
    assert len(await r.read()) == size


async def test_stream_out_of_range_is_416(rj):
    size = SMALL_MP3.stat().st_size
    r = await _stream(rj.client, headers={"Range": "bytes=99999999-"})
    assert r.status == 416
    assert r.headers["Content-Range"] == f"bytes */{size}"


async def test_stream_hostile_id_is_400(rj):
    r = await rj.client.get(
        f"/api/rj/stream/12ab?initData={quote(VALID_INIT, safe='')}")
    assert r.status == 400


async def test_stream_resolves_expired_media_once(rj):
    r = await _stream(rj.client, song_id="160887",
                      headers={"Range": "bytes=0-99"})
    assert r.status == 206
    assert len(await r.read()) == 100
    assert rj.media_hits["flaky.mp3"] == 2  # first 403, then the re-resolved URL


async def test_stream_media_still_403_is_502(rj):
    r = await _stream(rj.client, song_id="160889",
                      headers={"Range": "bytes=0-99"})
    assert r.status == 502
    assert rj.media_hits["flaky2.mp3"] == 2  # exactly one retry


async def test_stream_rejects_media_outside_allowed_hosts(rj):
    rj.app["rj"].media_hosts = ("example.com",)
    r = await _stream(rj.client, headers={"Range": "bytes=0-99"})
    assert r.status == 502


async def test_stream_stalled_body_closes_honestly(rj):
    # 0.4s still trips on the fake's 1s stall, with headroom for CI load
    rj.app["rj"].timeout = ClientTimeout(total=None, sock_read=0.4)
    r = await _stream(rj.client, song_id="160888",
                      headers={"Range": "bytes=0-63"})
    assert r.status == 206  # headers were already committed
    body = await r.read()
    assert len(body) < 64  # the stalled remainder never arrives


async def test_unknown_song_stream_is_404(rj):
    size = SMALL_MP3.stat().st_size
    assert size  # fixture sanity
    r = await _stream(rj.client, song_id="999999")
    assert r.status == 404
    assert "error" in await r.json()


# ---------------------------------------------------------------------------
# covers
# ---------------------------------------------------------------------------

async def test_cover_proxies_and_caches(rj):
    await rj.client.get("/api/rj/browse?feed=trending")
    r = await rj.client.get("/api/rj/cover/160886")
    assert r.status == 200
    assert r.headers["Content-Type"] == "image/jpeg"
    assert (await r.read())[:2] == b"\xff\xd8"
    hits = rj.media_hits["cover.jpg"]
    r2 = await rj.client.get("/api/rj/cover/160886")
    assert r2.status == 200
    assert rj.media_hits["cover.jpg"] == hits  # served from the cache


async def test_cover_unknown_id_is_404(rj):
    r = await rj.client.get("/api/rj/cover/999999")
    assert r.status == 404


async def test_cover_hostile_id_is_400(rj):
    r = await rj.client.get("/api/rj/cover/..%2Fetc")
    assert r.status in (400, 404)


async def test_stream_reuses_the_resolved_media_link(rj):
    """Seeking issues many Range requests; the signed link is resolved
    once per TTL instead of once per request."""
    url = "/api/rj/stream/160886?initData=" + quote(VALID_INIT, safe="")
    for _ in range(3):
        r = await rj.client.get(url)
        assert r.status in (200, 206)
    assert rj.song_hits["160886"] == 1


# ---------------------------------------------------------------------------
# R14 — bounded upstream, honest failure
# ---------------------------------------------------------------------------

async def test_browse_timeout_is_504(rj):
    rj.app["rj"].timeout = ClientTimeout(total=0.2, sock_read=0.2)
    r = await rj.client.get("/api/rj/browse?feed=trending&page=77")
    assert r.status == 504
    body = await r.json()
    assert "took too long" in body["error"]


async def test_browse_upstream_5xx_is_502(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending&page=88")
    assert r.status == 502
    assert (await r.json())["error"] == \
        "RadioJavan is unavailable right now. Try again."


async def test_browse_non_array_payload_is_502(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending&page=99")
    assert r.status == 502


async def test_browse_success_false_is_502(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending&page=66")
    assert r.status == 502


async def test_browse_html_200_is_502(rj):
    r = await rj.client.get("/api/rj/browse?feed=trending&page=55")
    assert r.status == 502


# ---------------------------------------------------------------------------
# normalization units
# ---------------------------------------------------------------------------

def test_rj_item_drops_a_malformed_id():
    item = rj_item({"title": "x", "artist": "a"})
    assert item["id"] == ""  # never the literal "None"


def test_rj_artist_lite_accepts_photo_thumb():
    artist = rj_artist_lite({"name": "A", "photo_thumb": "https://cdn/x.jpg"})
    assert artist["photo"] == "https://cdn/x.jpg"


def test_rj_artist_lite_normalizes_followers():
    assert rj_artist_lite({"name": "A", "followers": {"count": 12}})["followers"] == 12
    assert rj_artist_lite({"name": "A", "followers": "1,234"})["followers"] == 1234
    assert rj_artist_lite({"name": "A"})["followers"] is None


# ---------------------------------------------------------------------------
# R4 / R8 / R9 — song detail and Save
# ---------------------------------------------------------------------------

def _fresh_tg_id() -> int:
    return 2_000_000_000 + int(uuid.uuid4().int % 100_000_000)


def _drop_user_rows(tg_id: int) -> None:
    db = SessionLocal()
    try:
        db.execute(text("delete from logs where tg_id = :t"), {"t": tg_id})
        db.query(Track).filter(Track.tg_id == tg_id).delete(
            synchronize_session=False)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def save_user():
    tg_id = _fresh_tg_id()
    yield tg_id
    _drop_user_rows(tg_id)


@pytest.fixture(autouse=True)
async def _isolate_db_breaker():
    decorators._db_breaker.reset()
    yield
    await decorators.join_pending_db_work()
    decorators._db_breaker.reset()


def _init(tg_id: int) -> str:
    return make_init_data(user_params(tg_id))


def _ok_bot(rj):
    """Give the AsyncMock a Telegram-shaped send_audio response."""
    rj.bot.send_audio.return_value.audio.file_id = "AgF-rj-file"
    rj.bot.send_audio.return_value.message_id = 7


async def _post_save(rj, tg_id: int, song_id: str = "160886"):
    return await rj.client.post(
        "/api/rj/save", json={"id": song_id, "initData": _init(tg_id)})


async def _wait_save(rj, tg_id: int, job_id: str) -> dict:
    url = "/api/rj/save/" + job_id + "?initData=" + quote(_init(tg_id), safe="")
    for _ in range(400):
        data = await (await rj.client.get(url)).json()
        if data["state"] in ("done", "error"):
            return data
        await asyncio.sleep(0.01)
    raise AssertionError("save job never reached a terminal state")


async def test_song_detail_is_anonymous_capable(rj):
    r = await rj.client.get("/api/rj/song/160886")
    assert r.status == 200
    data = await r.json()
    assert data["item"]["id"] == "160886"
    assert data["item"]["title"] == "Zakaria"
    assert data["saved"] is False
    assert data["lyric"]  # captured detail carries the lyric text
    assert data["item"]["cover_url"] == "/api/rj/cover/160886"
    text = await r.text()
    for key in ('"link"', '"hq_link"', '"lq_link"', '"hls_link"'):
        assert key not in text
    assert rj.origin not in text


async def test_song_detail_rejects_hostile_id(rj):
    for bad in ("../../etc/passwd", "123&url=http://evil", "x" * 13):
        r = await rj.client.get("/api/rj/song/" + quote(bad, safe=""))
        assert r.status in (400, 404)


async def test_song_detail_saved_flag_is_per_user(rj, save_user):
    _ok_bot(rj)
    first = await _post_save(rj, save_user)
    assert first.status == 202
    job = (await first.json())["job_id"]
    assert (await _wait_save(rj, save_user, job))["state"] == "done"
    await decorators.join_pending_db_work()

    url = "/api/rj/song/160886?initData=" + quote(_init(save_user), safe="")
    assert (await (await rj.client.get(url)).json())["saved"] is True
    # someone else (and an anonymous visitor) never sees this user's row
    other = _fresh_tg_id()
    url = "/api/rj/song/160886?initData=" + quote(_init(other), safe="")
    assert (await (await rj.client.get(url)).json())["saved"] is False
    assert (await (await rj.client.get("/api/rj/song/160886")).json())[
        "saved"] is False


async def test_save_delivers_records_and_deletes_staging(
        rj, save_user, tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(rj_save, "DOWNLOAD_MP3_PATH", str(staging))
    _ok_bot(rj)

    r = await _post_save(rj, save_user)
    assert r.status == 202
    job_id = (await r.json())["job_id"]
    assert (await _wait_save(rj, save_user, job_id))["state"] == "done"

    # R4: one send_audio, to the verified user, from the row's mp3 `link`
    assert rj.bot.send_audio.await_count == 1
    kwargs = rj.bot.send_audio.await_args.kwargs
    assert kwargs["chat_id"] == save_user
    assert kwargs["title"] == "Zakaria"
    assert kwargs["performer"] == "Sasy"
    assert rj.media_hits.get("mp3.mp3", 0) >= 1
    assert "hq.m4a" not in rj.media_hits and "lq.m4a" not in rj.media_hits

    # R8: no RadioJavan media bytes survive the save
    assert list(staging.glob("rj-*")) == []

    # R4: the library row exists for this user only
    await decorators.join_pending_db_work()
    db = SessionLocal()
    try:
        rows = cruds.recent_tracks(db, save_user)
        assert len(rows) == 1
        row = rows[0]
        assert row.track_key == "rj:160886"
        assert row.source == "radiojavan"
        assert row.file_id == "AgF-rj-file"
        assert row.orig_chat_id == save_user
        assert row.orig_message_id == 7
        assert cruds.count_tracks(db, _fresh_tg_id()) == 0
    finally:
        db.close()


async def test_save_is_idempotent(rj, save_user, tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(rj_save, "DOWNLOAD_MP3_PATH", str(staging))
    _ok_bot(rj)

    for _ in range(2):
        r = await _post_save(rj, save_user)
        assert r.status == 202
        job_id = (await r.json())["job_id"]
        data = await _wait_save(rj, save_user, job_id)
        assert data["state"] == "done"
        assert data["track_key"] == "rj:160886"

    await decorators.join_pending_db_work()
    db = SessionLocal()
    try:
        assert cruds.count_tracks(db, save_user) == 1
        assert cruds.recent_tracks(db, save_user)[0].request_count == 2
    finally:
        db.close()


async def test_save_requires_init_data(rj):
    r = await rj.client.post("/api/rj/save", json={"id": "160886"})
    assert r.status == 401
    job = await rj.client.get("/api/rj/save/deadbeef")
    assert job.status == 401


async def test_save_poll_is_owner_only(rj, save_user):
    rj.app["rj_saves"]["job1"] = {
        "id": "job1", "user_id": save_user, "song_id": "160886",
        "state": "done", "track_key": "rj:160886", "error": None,
        "created": time.time(),
    }
    other = _fresh_tg_id()
    r = await rj.client.get(
        "/api/rj/save/job1?initData=" + quote(_init(other), safe=""))
    assert r.status == 403


async def test_one_active_save_per_user(rj, save_user):
    rj.app["rj_saves"]["busy"] = {
        "id": "busy", "user_id": save_user, "song_id": "160886",
        "state": "downloading", "track_key": None, "error": None,
        "created": time.time(),
    }
    r = await _post_save(rj, save_user)
    assert r.status == 409


async def test_save_bad_id_is_400(rj, save_user):
    r = await rj.client.post(
        "/api/rj/save", json={"id": "../../etc/passwd",
                              "initData": _init(save_user)})
    assert r.status == 400


async def test_save_non_object_body_is_400(rj, save_user):
    r = await rj.client.post(
        "/api/rj/save?initData=" + quote(_init(save_user), safe=""),
        json=["160886"],
    )
    assert r.status == 400


async def test_save_upstream_failure_is_an_honest_error_state(
        rj, save_user, tmp_path, monkeypatch):
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(rj_save, "DOWNLOAD_MP3_PATH", str(staging))
    r = await _post_save(rj, save_user, song_id="999999")
    assert r.status == 202
    job_id = (await r.json())["job_id"]
    data = await _wait_save(rj, save_user, job_id)
    assert data["state"] == "error"
    assert data["error"]
    assert rj.bot.send_audio.await_count == 0
    assert list(staging.glob("rj-*")) == []


async def test_save_aborts_an_oversized_media_body(rj, save_user, monkeypatch):
    """No size ceiling would let a hostile/long body fill the disk."""
    monkeypatch.setattr(rj_save, "MAX_BYTES", 8)
    _ok_bot(rj)
    r = await _post_save(rj, save_user)
    job_id = (await r.json())["job_id"]
    data = await _wait_save(rj, save_user, job_id)
    assert data["state"] == "error"
    assert rj.bot.send_audio.await_count == 0


# ---------------------------------------------------------------------------
# R10 — saved RJ rows: library origin, "Get again" restores from the catalog
# ---------------------------------------------------------------------------

def _seed_rj_row(tg_id: int, *, file_id=None, key="rj:160886", count=2):
    db = SessionLocal()
    try:
        db.add(Track(
            tg_id=tg_id, track_key=key, title="Zakaria", artist="Sasy",
            album="", duration_sec=267, cover_url=None, spotify_url=None,
            source="radiojavan", file_id=file_id, request_count=count,
        ))
        db.commit()
    finally:
        db.close()


async def test_saved_rj_row_is_a_library_row(rj, save_user):
    _ok_bot(rj)
    job = (await (await _post_save(rj, save_user)).json())["job_id"]
    assert (await _wait_save(rj, save_user, job))["state"] == "done"
    await decorators.join_pending_db_work()  # the library upsert is a DB task

    url = "/api/library?view=latest&initData=" + quote(_init(save_user),
                                                       safe="")
    data = await (await rj.client.get(url)).json()
    row = next(t for t in data["tracks"] if t["track_key"] == "rj:160886")
    assert row["source"] == "radiojavan"
    assert row["origin"] == "library"
    assert row["has_stream"] is True
    assert "cover_url" not in row


class _LibUpstream:
    def __init__(self, data: bytes):
        self.data = data

    async def get(self, url, headers=None, timeout=None):
        return _LibResp(self.data)

    async def close(self):
        pass


class _LibResp:
    status = 200
    headers = {"Content-Type": "audio/mpeg"}

    def __init__(self, data: bytes):
        self._data = data

    class _Content:
        def __init__(self, data):
            self._data = data

        async def iter_chunked(self, size):
            yield self._data

    @property
    def content(self):
        return self._Content(self._data)

    def release(self):
        pass


async def test_saved_rj_row_streams_through_the_library_proxy(
        rj, save_user, monkeypatch):
    """R10 server half: a saved rj:<id> row with a file_id plays through
    the Telegram file proxy, never through /api/rj/stream."""
    from types import SimpleNamespace

    _seed_rj_row(save_user, file_id="AgRJfile")
    monkeypatch.setattr(webapp, "_stream_session",
                        lambda app: _LibUpstream(b"rj-bytes"))
    rj.bot.get_file = AsyncMock(return_value=SimpleNamespace(
        file_path="https://api.telegram.org/file/botx/music/rj.mp3"))

    r = await rj.client.get(
        "/api/library/track/rj%3A160886/stream",
        params={"initData": _init(save_user)})
    assert r.status == 200
    assert await r.read() == b"rj-bytes"
    assert rj.bot.get_file.await_args.args[0] == "AgRJfile"


async def _wait_resend(rj, tg_id, key):
    url = ("/api/library/track/" + quote(key, safe="") +
           "/resend/status?initData=" + quote(_init(tg_id), safe=""))
    for _ in range(200):
        data = await (await rj.client.get(url)).json()
        if data["state"] in ("sent", "failed"):
            return data
        await asyncio.sleep(0.01)
    raise AssertionError("resend job never reached a terminal state")


async def test_get_again_on_a_saved_rj_row_refetches_the_catalog(
        rj, save_user, monkeypatch):
    _seed_rj_row(save_user, file_id=None)
    calls = []

    async def fake_redownload_rj(app, tg_id, song_id, status):
        calls.append((song_id, tg_id))
        status["state"] = "sent"

    async def boom(*a, **kw):
        raise AssertionError("an RJ row must never take the Spotify path")

    monkeypatch.setattr(webapp, "_redownload_rj", fake_redownload_rj)
    monkeypatch.setattr(webapp, "_redownload_spotify", boom)

    r = await rj.client.post(
        "/api/library/track/rj%3A160886/resend",
        json={"initData": _init(save_user)})
    assert r.status == 200
    assert (await r.json()) == {"state": "queued"}
    assert calls == [("160886", save_user)]
    assert (await _wait_resend(rj, save_user, "rj:160886"))["state"] == "sent"


async def test_get_again_rejects_a_malformed_rj_key(rj, save_user):
    _seed_rj_row(save_user, file_id=None, key="rj:not-a-song")
    r = await rj.client.post(
        "/api/library/track/rj%3Anot-a-song/resend",
        json={"initData": _init(save_user)})
    assert r.status == 409


async def test_restore_rj_delivers_without_double_counting(
        rj, save_user, monkeypatch):
    """Chat surface: the "Get again" on a saved RJ row goes to the
    catalog, acks the callback, removes the working note and counts the
    re-send."""
    from bot.handlers.music import library as lib_handler
    from utils.library import LibraryTrack

    _seed_rj_row(save_user, file_id=None)
    saved = []

    async def fake_save(bot, tg_id, song_id, *, api):
        saved.append((tg_id, song_id))
        return {"state": "done", "track_key": "rj:" + song_id, "error": None,
                "file_ref": ("AgX", tg_id, 9)}

    monkeypatch.setattr(rj_save, "save_rj_song", fake_save)
    cq = AsyncMock()
    note = AsyncMock()
    context = SimpleNamespace(bot=rj.bot, rj=None)
    context.bot.send_message = AsyncMock(return_value=note)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=save_user),
        effective_user=SimpleNamespace(id=save_user))
    track = LibraryTrack(
        track_key="rj:160886", title="Zakaria", artist="Sasy", album="",
        duration_sec=267, cover_url=None, spotify_url=None,
        source="radiojavan", file_id=None, orig_chat_id=None,
        orig_message_id=None, request_count=2, added_on=None,
        last_requested=None)

    await lib_handler._restore_rj(cq, update, context, save_user, save_user,
                                  track)
    assert saved == [(save_user, "160886")]
    cq.answer.assert_awaited()
    note.delete.assert_awaited()
    await decorators.join_pending_db_work()
    db = SessionLocal()
    try:
        row = db.query(Track).filter(Track.tg_id == save_user,
                                     Track.track_key == "rj:160886").one()
        # the save's delivery upsert owns the count; restore must not add a
        # second increment on top of it
        assert row.request_count == 2
    finally:
        db.close()


async def test_restore_rj_failure_stays_honest(rj, save_user, monkeypatch):
    from bot.handlers.music import library as lib_handler
    from utils.library import LibraryTrack

    async def fake_save(bot, tg_id, song_id, *, api):
        return {"state": "error", "track_key": "rj:" + song_id,
                "error": "RadioJavan is unavailable right now. Try again.",
                "file_ref": None}

    monkeypatch.setattr(rj_save, "save_rj_song", fake_save)
    note = AsyncMock()
    rj.bot.send_message = AsyncMock(return_value=note)
    context = SimpleNamespace(bot=rj.bot, rj=None)
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=save_user),
        effective_user=SimpleNamespace(id=save_user))
    track = LibraryTrack(
        track_key="rj:160886", title="Zakaria", artist="Sasy", album="",
        duration_sec=267, cover_url=None, spotify_url=None,
        source="radiojavan", file_id=None, orig_chat_id=None,
        orig_message_id=None, request_count=2, added_on=None,
        last_requested=None)

    await lib_handler._restore_rj(AsyncMock(), update, context, save_user,
                                  save_user, track)
    note.edit_text.assert_awaited()
    assert "couldn't restore" in note.edit_text.await_args.args[0]


async def test_redeliver_marks_a_fidless_rj_row_for_the_catalog():
    """utils.resend must return redownload_rj (never redownload) for an
    RJ row — even when a Spotify URL somehow lingers on it."""
    import utils.resend as resend
    from utils.library import LibraryTrack

    track = LibraryTrack(
        track_key="rj:160886", title="Zakaria", artist="Sasy", album="",
        duration_sec=267, cover_url=None,
        spotify_url="https://open.spotify.com/track/abc",
        source="radiojavan", file_id=None, orig_chat_id=None,
        orig_message_id=None, request_count=2, added_on=None,
        last_requested=None)
    bot = AsyncMock()
    result = await resend.redeliver(bot, chat_id=1, track=track)
    assert result["state"] == resend.REDOWNLOAD_RJ
    bot.send_audio.assert_not_awaited()


# ---------------------------------------------------------------------------
# R5 / R6 — artist and playlist pages
# ---------------------------------------------------------------------------

async def test_artist_page_returns_hero_and_songs(rj):
    r = await rj.client.get("/api/rj/artist?name=Sasy")
    assert r.status == 200
    data = await r.json()
    assert data["name"] == "Sasy"
    assert data["photo"] == "/api/rj/art/artist/Sasy"
    assert data["followers"] == 290126
    assert len(data["songs"]) == 6
    raw = fixture("artist_sasy.json")["mp3s"]
    assert [str(row["id"]) for row in raw] == [s["id"] for s in data["songs"]]
    assert data["songs"][0]["title"] == "Zakaria"
    text = await r.text()
    for key in ('"link"', '"hq_link"', '"lq_link"', '"hls_link"'):
        assert key not in text
    assert rj.origin not in text
    assert data["songs"][0]["cover_url"].startswith("/api/rj/cover/")


@pytest.mark.parametrize("query", [
    "name=",
    "name=%20%20",
    "name=" + "a" * 200,
])
async def test_artist_page_rejects_hostile_input(rj, query):
    r = await rj.client.get("/api/rj/artist?" + query)
    assert r.status == 400


async def test_artist_art_resolves_a_name_with_a_slash(rj):
    """The art key is percent-encoded; aiohttp unquotes it back before the
    handler, so `A/B` must still reach the proxy (never a dead letter tile)."""
    r = await rj.client.get("/api/rj/art/artist/A%2FB")
    assert r.status == 200
    assert r.headers["Content-Type"] == "image/jpeg"


async def test_artist_page_unknown_is_404(rj):
    r = await rj.client.get("/api/rj/artist?name=Nobody")
    assert r.status == 404
    assert "error" in await r.json()


async def test_playlist_page_returns_ordered_tracks(rj):
    r = await rj.client.get("/api/rj/playlist/fa1b2a5c347f")
    assert r.status == 200
    data = await r.json()
    assert data["title"] == "Best of Sasy"
    assert data["count"] == 32
    assert data["owner"] == "By Radio Javan"
    assert data["cover_url"] == "/api/rj/art/playlist/fa1b2a5c347f"
    # the capture has 6 items (items is the complete list, not `count`)
    assert [i["title"] for i in data["items"]][:3] == [
        "Zakaria", "Iran Halet Khoob Misheh", "Marmoolak"]
    raw = fixture("playlist_best_of_sasy.json")["items"]
    assert [str(row["id"]) for row in raw] == [i["id"] for i in data["items"]]
    assert all(i["cover_url"].startswith("/api/rj/cover/")
               for i in data["items"])
    assert rj.origin not in await r.text()


@pytest.mark.parametrize("bad", ["../../etc/passwd", "ZZZZZZZZ", "abc", ""])
async def test_playlist_page_rejects_hostile_id(rj, bad):
    r = await rj.client.get("/api/rj/playlist/" + quote(bad, safe=""))
    assert r.status in (400, 404)


async def test_playlist_page_unknown_is_404(rj):
    r = await rj.client.get("/api/rj/playlist/f00000000000")
    assert r.status == 404
    assert "error" in await r.json()


# ---------------------------------------------------------------------------
# R11 — entry points: the route, the bot command, the in-app link
# ---------------------------------------------------------------------------

async def test_radiojavan_route_serves_the_spa(rj):
    index = (ROOT.parent / "web" / "static" / "index.html").read_text(
        encoding="utf-8")
    for path in ("/radiojavan", "/radiojavan/"):
        r = await rj.client.get(path)
        assert r.status == 200
        assert await r.text() == index


def _private_update(chat_id: int = 7):
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type="private"),
        effective_user=SimpleNamespace(id=chat_id),
    )


def _callback_data(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row
            if b.callback_data]


async def test_radiojavan_command_replies_with_the_menu(monkeypatch):
    from bot.handlers import radiojavan

    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL",
                        "https://app.test/")
    bot = AsyncMock()
    await radiojavan.handler(_private_update(), SimpleNamespace(bot=bot))

    assert bot.send_message.await_count == 1
    kw = bot.send_message.await_args.kwargs
    assert kw["chat_id"] == 7
    markup = kw["reply_markup"]
    callbacks = _callback_data(markup)
    for cb in ("rj:feed:featured:1", "rj:feed:trending:1",
               "rj:feed:popular:1", "rj:search"):
        assert cb in callbacks
    button = next(b for row in markup.inline_keyboard for b in row
                  if b.web_app is not None)
    assert button.text == "Open RadioJavan"
    assert button.web_app.url == "https://app.test/radiojavan"


async def test_radiojavan_command_renders_the_menu_without_a_mini_app(
        monkeypatch):
    from bot.handlers import radiojavan

    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL", "")
    bot = AsyncMock()
    await radiojavan.handler(_private_update(), SimpleNamespace(bot=bot))

    assert bot.send_message.await_count == 1
    kw = bot.send_message.await_args.kwargs
    markup = kw["reply_markup"]
    assert "rj:feed:trending:1" in _callback_data(markup)
    # only the Open-in-app button is dropped
    assert all(b.web_app is None
               for row in markup.inline_keyboard for b in row)
    assert "MINIAPP_URL" not in kw["text"]


def test_radiojavan_command_is_registered():
    from utils import shared_handlers

    commands = {
        next(iter(h.commands)) for h in shared_handlers.shared_handlers
    }
    assert "radiojavan" in commands


def test_main_app_links_to_the_catalog():
    source = (ROOT.parent / "web" / "frontend" / "src" / "components"
              / "download-tab.tsx").read_text(encoding="utf-8")
    assert 'href="/radiojavan"' in source
    assert "{COPY.rjTitle}" in source


# ---------------------------------------------------------------------------
# R12 / R13 / R15 — states, keyboard/a11y, tokens-only styling
# ---------------------------------------------------------------------------

def _spa() -> str:
    root = ROOT.parent / "web" / "frontend" / "src"
    return "\n".join(
        p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file() and p.suffix in (".ts", ".tsx")
        and "__tests__" not in p.parts
    )


def test_loading_state_is_six_skeleton_tiles():
    tile = (ROOT.parent / "web" / "frontend" / "src" / "rj"
            / "tile.tsx").read_text(encoding="utf-8")
    assert "length: 6" in tile
    assert 'aria-hidden="true"' in tile
    # every catalog grid reuses it
    page = (ROOT.parent / "web" / "frontend" / "src" / "rj"
            / "radiojavan-page.tsx").read_text(encoding="utf-8")
    assert "<SkeletonGrid />" in page


def test_states_never_render_bare_text():
    src = _spa()
    # empty / error / no-match are all the State Box with a Retry (R12)
    assert src.count('className="statebox"') >= 3
    assert "COPY.rjErrorTitle" in src and "COPY.rjRetry" in src


def test_tiles_and_rows_are_keyboard_operable():
    root = ROOT.parent / "web" / "frontend" / "src" / "rj"
    src = "\n".join(p.read_text(encoding="utf-8")
                     for p in sorted(root.rglob("*.tsx")))
    tile = (root / "tile.tsx").read_text(encoding="utf-8")
    # 002 U5: the wrapper is inert; two sibling native buttons carry the
    # Play and More actions with distinct accessible names (R9).
    assert 'className="tile"' in tile
    assert 'className="rj-tile-play"' in tile
    assert 'className="rj-tile-more"' in tile
    assert tile.count('type="button"') >= 2
    assert "aria-label={tileLabel(track)}" in tile
    assert "aria-label={tileMoreLabel(track)}" in tile
    assert 'role="button"' not in tile
    assert "tabIndex" not in tile
    assert 'aria-live="polite"' in src
    assert "aria-pressed={f === feed}" in src

    # 002 U6: the add key lives in the shared player bar, outside src/rj —
    # scan it here too so the key really is gated (R13), not just the
    # catalog folder.
    bar = (ROOT.parent / "web" / "frontend" / "src" / "components"
           / "player-bar.tsx").read_text(encoding="utf-8")
    assert 'className="rj-pb-add"' in bar
    assert "aria-label={COPY.rjAddToMyMusic}" in bar
    assert 'aria-pressed={save.state === "saved"}' in bar
    assert 'type="button"' in bar
    assert bar.count("<button") >= 2  # add key + transport


def test_reduced_motion_is_honoured():
    css = (ROOT.parent / "web" / "frontend" / "src"
           / "styles.css").read_text(encoding="utf-8")
    assert "@media (prefers-reduced-motion:reduce)" in css


def test_rj_styles_use_design_tokens_only():
    """R15: the RadioJavan page adds no new colour — every `.rj-*` rule
    uses a var(--…) token, never a literal hex/rgb value."""
    css = (ROOT.parent / "web" / "frontend" / "src"
           / "styles.css").read_text(encoding="utf-8")
    rules = [(selector, body)
             for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
             if ".rj-" in selector]
    assert len(rules) >= 20, "the .rj-* rule scan found too little"
    selectors = " ".join(selector for selector, _ in rules)
    # 002 U5/U6: the new controls are actually inside the gate — a rename
    # out of the .rj- namespace would silently escape it.
    for cls in (".rj-tile-play", ".rj-tile-more", ".rj-pb-add"):
        assert cls in selectors, cls
    for selector, body in rules:
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", body), selector
        assert "rgb(" not in body and "rgba(" not in body, selector


def test_search_distinguishes_no_match_from_a_blank_query():
    page = (ROOT.parent / "web" / "frontend" / "src" / "rj"
            / "radiojavan-page.tsx").read_text(encoding="utf-8")
    search = (ROOT.parent / "web" / "frontend" / "src" / "rj"
              / "search.tsx").read_text(encoding="utf-8")
    # a blank query keeps the feeds (never a request)
    assert 'if (!q) {' in page
    # no matches is its own copy, not the generic empty feed
    assert "COPY.rjNoMatches(query)" in search
    assert "COPY.rjEmptyTitle" not in search


# ---------------------------------------------------------------------------
# R16 — user-facing copy is pinned against the React source tree
# ---------------------------------------------------------------------------

def test_copy_is_pinned():
    source = (ROOT.parent / "web" / "frontend" / "src" / "copy.ts").read_text(
        encoding="utf-8")
    pinned = [
        'rjTitle: "RadioJavan"',
        'rjFeatured: "Featured"',
        'rjTrending: "Trending"',
        'rjPopular: "Popular"',
        'rjSave: "Save to My music"',
        'rjSaving: "Saving…"',
        'rjSaved: "Saved"',
        'rjPlay: "Play"',
        'rjErrorDesc: "RadioJavan is unavailable right now. Try again."',
    ]
    for line in pinned:
        assert line in source, line
    assert UNAVAILABLE == "RadioJavan is unavailable right now. Try again."


# ---------------------------------------------------------------------------
# R11 (route half) — /radiojavan serves the SPA
# ---------------------------------------------------------------------------

async def test_radiojavan_route_trailing_slash_also_serves_the_spa(rj):
    r = await rj.client.get("/radiojavan/")
    assert r.status == 200
    static = ROOT.parent / "web" / "static" / "index.html"
    assert await r.text() == static.read_text(encoding="utf-8")

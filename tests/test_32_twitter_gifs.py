"""#32 X/Twitter GIF packs (cycle 003 U1).

Drives the real dispatcher, download task, pack handlers and conversation
wiring against an aiohttp fake of the syndication endpoint (trimmed live
captures under tests/fixtures/twitter/), the Postgres test DB, a fake bot
and an injected `tw_probe`. The committed MP4s are real media so the
`ffprobe` classifier is exercised for real; the handler tests inject the
probe result to keep classification independent of the wire bytes.

The fake upstream rewrites the captured `video.twimg.com` URLs to its own
origin; the client is built with `media_hosts=("127.0.0.1",)`, so the
allowlist is exercised exactly as in production (a non-listed host in a
response is dropped, never fetched).
"""
import asyncio
import json
import os
import re
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer
from telegram.error import BadRequest, RetryAfter

import cruds.gifs as gif_cruds
from bot.handlers import dispatch
from bot.handlers.twitter import download as tw_download
from bot.handlers.twitter import packs as tw_packs
from configurations import settings
from connectors.db import SessionLocal
from connectors.twitter import (
    TwInvalid,
    TwMedia,
    TwMediaTooLarge,
    TwNotFound,
    TwUnavailable,
    TwitterClient,
)
from models.gif import Gif
from models.gif_pack import GifPack
from utils import copy, keyboards, link_detect
from utils.constants.states import GIF_PACK_NAME_STATE, HOME_STATE
from utils.tasks import DONE, FAILED, get_registry

FIXTURES = Path(__file__).parent / "fixtures" / "twitter"
SILENT = (FIXTURES / "silent.mp4").read_bytes()
AUDIO = (FIXTURES / "audio.mp4").read_bytes()

GIF_TWEET = "2130713851201011792"
TEXT_TWEET = "2131049275282923904"
AUDIO_TWEET = "2130000000000000004"
PHOTO_TWEET = "2130000000000000001"
BADHOST_TWEET = "2130000000000000002"
MULTI_TWEET = "2130000000000000003"

DEFAULT_TWEETS = {
    GIF_TWEET: "tweet_gif.json",
    TEXT_TWEET: "tweet_text.json",
    AUDIO_TWEET: "tweet_audio.json",
    PHOTO_TWEET: "tweet_photo.json",
    BADHOST_TWEET: "tweet_badhost.json",
    MULTI_TWEET: "tweet_multi.json",
}


# --- DB fixtures -------------------------------------------------------------

@pytest.fixture(scope="session", autouse=True)
def _gif_tables():
    """The two new tables exist even on a DB built before this cycle."""
    from connectors.db import engine
    GifPack.__table__.create(engine, checkfirst=True)
    Gif.__table__.create(engine, checkfirst=True)


def _fresh_tg_id() -> int:
    return 2_000_000_000 + int(uuid.uuid4().int % 100_000_000)


@pytest.fixture
def tw_user():
    tg_id = _fresh_tg_id()
    yield tg_id
    db = SessionLocal()
    try:
        db.query(Gif).filter(Gif.tg_id == tg_id).delete(
            synchronize_session=False)
        db.query(GifPack).filter(GifPack.tg_id == tg_id).delete(
            synchronize_session=False)
        db.commit()
    finally:
        db.close()


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


def _db_call(fn, *args, **kwargs):
    """One cruds call in its own short-lived session (fresh state)."""
    session = SessionLocal()
    try:
        return fn(session, *args, **kwargs)
    finally:
        session.close()


# --- fake syndication + media wire ------------------------------------------

def make_tw_app(tweets: dict[str, str], media: dict[str, bytes],
                calls: dict) -> web.Application:
    app = web.Application()

    async def tweet(request):
        tweet_id = request.query.get("id", "")
        calls["tweets"].append(
            (tweet_id, request.query.get("lang"), request.query.get("token")))
        kind = tweets.get(tweet_id)
        if kind is None:
            return web.json_response({}, status=200)
        if kind == "404":
            return web.Response(status=404, text="<html>gone</html>",
                                content_type="text/html")
        if kind == "empty":
            return web.json_response({}, status=200)
        data = json.loads((FIXTURES / kind).read_text(encoding="utf-8"))
        origin = f"{request.scheme}://{request.host}"
        for item in (data.get("mediaDetails") or []):
            for variant in ((item.get("video_info") or {})
                            .get("variants") or []):
                url = variant.get("url") or ""
                if url.startswith("https://video.twimg.com/"):
                    variant["url"] = (
                        f"{origin}/media/{url.rsplit('/', 1)[-1]}")
        return web.json_response(data)

    async def media_file(request):
        name = request.match_info["name"]
        calls["media"].append(name)
        if name.startswith("redirect-"):
            raise web.HTTPFound(location="https://evil.example/x.mp4")
        body = media.get(name)
        if body is None:
            return web.Response(status=404)
        return web.Response(body=body, content_type="video/mp4")

    app.router.add_get("/tweet-result", tweet)
    app.router.add_get("/media/{name}", media_file)
    return app


@asynccontextmanager
async def tw_upstream(*, tweets=None, media=None):
    calls = {"tweets": [], "media": []}
    upstream = TestServer(make_tw_app(
        tweets or DEFAULT_TWEETS,
        {"high.mp4": SILENT} if media is None else media,
        calls,
    ))
    await upstream.start_server()
    origin = str(upstream.make_url("/")).rstrip("/")
    client = TwitterClient(base=origin, media_hosts=("127.0.0.1",))
    try:
        yield SimpleNamespace(client=client, origin=origin, calls=calls)
    finally:
        await client.close()
        await upstream.close()


# --- fake bot / update builders ---------------------------------------------

class FakeBot:
    def __init__(self):
        self._id = 100
        self.sent_messages: list = []
        self.sent_animations: list = []
        self.animation_inputs: list = []
        self.edits: list = []
        self.markup_edits: list = []
        # U4: a rejected stored handle and a flood (R9/R14) are wire-level
        # behaviours of Telegram, faked here — never by patching the
        # handler.
        self.bad_file_ids: set[str] = set()
        self.flood_after: int | None = None
        self.flood_seconds: int = 0
        # U4-fix: the batch is a background job; the gate lets a test hold
        # it mid-send (a real "second tap while sending"), and the attempt
        # counter proves a flood stops the loop after one try.
        self.send_gate: asyncio.Event | None = None
        self.send_attempts: int = 0
        # Callback acknowledgements (a real `telegram.Update` answers its
        # query through the bot, so the conversation-path tests read them
        # here instead of on the update).
        self.answers: list = []

    def _next(self) -> int:
        self._id += 1
        return self._id

    async def answer_callback_query(self, callback_query_id, text=None,
                                    **kwargs):
        self.answers.append(SimpleNamespace(
            callback_query_id=callback_query_id, text=text))
        return True

    async def send_message(self, chat_id, text=None, **kwargs):
        message_id = self._next()
        self.sent_messages.append(SimpleNamespace(
            chat_id=chat_id, text=text, message_id=message_id, **kwargs))
        return SimpleNamespace(message_id=message_id, chat_id=chat_id)

    async def send_animation(self, chat_id, animation=None, **kwargs):
        self.send_attempts += 1
        if self.flood_after is not None and len(
                self.sent_animations) >= self.flood_after:
            raise RetryAfter(self.flood_seconds)
        if isinstance(animation, str) and animation in self.bad_file_ids:
            raise BadRequest(
                "Wrong file identifier/HTTP URL specified")
        if self.send_gate is not None:
            await self.send_gate.wait()
        message_id = self._next()
        self.animation_inputs.append(animation)
        kwargs.setdefault("reply_markup", None)
        # Like Telegram: a re-sent handle keeps its file_id; an uploaded
        # file gets a fresh one.
        file_id = animation if isinstance(animation, str) else f"FILE{message_id}"
        message = SimpleNamespace(
            chat_id=chat_id, message_id=message_id,
            animation=SimpleNamespace(file_id=file_id), **kwargs)
        self.sent_animations.append(message)
        return message

    async def edit_message_text(self, chat_id, message_id, text, **kwargs):
        self.edits.append(SimpleNamespace(
            chat_id=chat_id, message_id=message_id, text=text, **kwargs))
        return True

    async def edit_message_reply_markup(self, chat_id, message_id,
                                        reply_markup=None):
        self.markup_edits.append(SimpleNamespace(
            chat_id=chat_id, message_id=message_id,
            reply_markup=reply_markup))
        return True

    async def send_chat_action(self, chat_id=None, action=None):
        return True


def make_context(client=None, probe=None, bot=None):
    bot_data = {}
    if client is not None:
        bot_data["tw_client"] = client
    if probe is not None:
        bot_data["tw_probe"] = probe
    return SimpleNamespace(
        bot=bot or FakeBot(),
        application=SimpleNamespace(bot_data=bot_data),
        user_data={},
    )


def make_link_update(url: str, *, tg_id: int, chat_type: str = "private"):
    message = SimpleNamespace(
        text=url, message_id=500, chat_id=tg_id, reply_text=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=tg_id),
        effective_chat=SimpleNamespace(id=tg_id, type=chat_type),
        effective_message=message,
        callback_query=None,
    )


def make_text_update(text: str, *, tg_id: int, chat_type: str = "private",
                     message_id: int = 701):
    message = SimpleNamespace(text=text, message_id=message_id,
                              chat_id=tg_id, reply_text=AsyncMock())
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=tg_id),
        effective_chat=SimpleNamespace(id=tg_id, type=chat_type),
        effective_message=message,
        callback_query=None,
    )


def make_callback(data: str, *, tg_id: int, chat_type: str = "private",
                  message=None):
    message = message or SimpleNamespace(
        chat_id=tg_id, message_id=600,
        edit_text=AsyncMock(), reply_text=AsyncMock())
    cq = SimpleNamespace(data=data, message=message, answer=AsyncMock())
    return SimpleNamespace(
        callback_query=cq,
        effective_user=SimpleNamespace(id=tg_id),
        effective_chat=SimpleNamespace(id=tg_id, type=chat_type),
        effective_message=message,
        user_data={},
    )


def make_real_callback(data: str, *, tg_id: int, bot, update_id: int = 1):
    """A REAL `telegram.Update` carrying one callback tap.

    The conversation's handlers only accept `telegram.Update`
    (`CallbackQueryHandler.check_update` is an isinstance gate), and a
    real query's `answer()` goes through the bot — so the conversation
    path is driven from JSON and its toasts land in `bot.answers`.
    """
    from telegram import Update

    return Update.de_json({
        "update_id": update_id,
        "callback_query": {
            "id": str(update_id),
            "from": {"id": tg_id, "is_bot": False, "first_name": "u"},
            "chat_instance": "ci",
            "data": data,
            "message": {
                "message_id": 600,
                "date": 0,
                "chat": {"id": tg_id, "type": "private"},
                "text": "gifs",
            },
        },
    }, bot)


def _callbacks(markup) -> list[str]:
    return [button.callback_data for row in markup.inline_keyboard
            for button in row if button.callback_data]


def _find(markup, prefix: str) -> str:
    for callback in _callbacks(markup):
        if callback.startswith(prefix):
            return callback
    raise AssertionError(f"no {prefix!r} in {_callbacks(markup)}")


def _labels(markup) -> list[str]:
    return [button.text for row in markup.inline_keyboard for button in row]


def _gif_id(markup) -> int:
    """The one GIF id every animation/menu markup carries (`gif:n:`)."""
    return int(_find(markup, "gif:n:").rsplit(":", 1)[1])


def _pack_buttons(markup) -> list[str]:
    return [cb for cb in _callbacks(markup) if cb.startswith("gif:a:")]


def _menu_pack_buttons(markup) -> list[str]:
    return [cb for cb in _callbacks(markup) if re.match(r"^gif:p:\d+$", cb)]


def _message(message_id: int, *, tg_id: int):
    """A tapped message (the animation or a picker card)."""
    return SimpleNamespace(chat_id=tg_id, message_id=message_id,
                           edit_text=AsyncMock(), reply_text=AsyncMock())


async def _run_pasted(client, *, tg_id: int, url: str,
                      probe=lambda path: False, chat_type: str = "private"):
    """The real dispatcher -> registered task -> awaited worker."""
    context = make_context(client, probe)
    update = make_link_update(url, tg_id=tg_id, chat_type=chat_type)
    await dispatch.handle_link(update, context)
    active = get_registry(context).active_for(tg_id)
    assert active, "the link must create one registered task"
    task = active[0]
    await task.worker
    return context, task


async def _tap_send(update, context):
    """Tap Send and await the background batch job (None when busy).

    `on_gif_send` always returns None (a Task return would become the
    conversation's `PendingState`), so the job is read from `bot_data`:
    no new task keyed to this user means the busy gate refused the tap.
    """
    key = update.effective_user.id
    jobs = context.application.bot_data.setdefault(tw_packs.GIF_JOBS_KEY, {})
    before = jobs.get(key)
    assert await tw_packs.on_gif_send(update, context) is None
    task = jobs.get(key)
    if task is None or task is before:
        return None
    await asyncio.wait_for(task, 2)
    return task


# --- connector ---------------------------------------------------------------

@pytest.mark.parametrize("url,expected", [
    ("https://x.com/shinya_dono/status/2130713851201011792", GIF_TWEET),
    ("https://twitter.com/u/statuses/456?s=20#top", "456"),
    ("https://mobile.x.com/i/web/status/789", "789"),
    ("https://x.com/i/status/0123", "0123"),
    ("https://x.com/someuser", None),
    ("https://x.com/someuser/status/abc", None),
    ("", None),
])
def test_parse_tweet_id(url, expected):
    assert tw_download.parse_tweet_id(url) == expected


def test_link_detect_routes_x_status_links():
    for url in (
        "https://x.com/u/status/123",
        "https://twitter.com/u/statuses/123",
        "https://mobile.x.com/i/web/status/123",
    ):
        assert link_detect.detect_media(url) == "twitter"


async def test_fetch_media_picks_highest_bitrate_and_sends_token():
    async with tw_upstream() as upstream:
        media = await upstream.client.fetch_media(GIF_TWEET)
        calls = dict(upstream.calls)
    assert len(media) == 1
    item = media[0]
    assert isinstance(item, TwMedia)
    assert item.tweet_id == GIF_TWEET
    assert item.author == "shinya_dono"
    assert item.mp4_url.endswith("/high.mp4")
    assert (item.width, item.height) == (358, 438)
    assert item.duration_ms == 2800
    assert calls["tweets"] == [(GIF_TWEET, "en", "a")]
    assert calls["media"] == []  # one request per call, no media GET


async def test_fetch_media_text_tweet_has_no_media():
    async with tw_upstream() as upstream:
        assert await upstream.client.fetch_media(TEXT_TWEET) == []


async def test_fetch_media_photo_only_tweet_has_no_media():
    async with tw_upstream() as upstream:
        assert await upstream.client.fetch_media(PHOTO_TWEET) == []


async def test_fetch_media_drops_a_media_url_outside_the_allowlist():
    async with tw_upstream() as upstream:
        assert await upstream.client.fetch_media(BADHOST_TWEET) == []
        calls = dict(upstream.calls)
    assert calls["media"] == []


async def test_fetch_media_bare_object_is_unavailable():
    async with tw_upstream(tweets={GIF_TWEET: "empty"}) as upstream:
        with pytest.raises(TwUnavailable):
            await upstream.client.fetch_media(GIF_TWEET)


async def test_fetch_media_404_is_not_found():
    async with tw_upstream(tweets={GIF_TWEET: "404"}) as upstream:
        with pytest.raises(TwNotFound):
            await upstream.client.fetch_media(GIF_TWEET)


async def test_fetch_media_non_numeric_id_is_invalid_without_a_request():
    async with tw_upstream() as upstream:
        with pytest.raises(TwInvalid):
            await upstream.client.fetch_media("12ab")
        calls = dict(upstream.calls)
    assert calls["tweets"] == []


def test_error_hierarchy_statuses():
    assert TwNotFound().status == 404
    assert TwInvalid().status == 400
    assert TwUnavailable().status == 502
    assert TwMediaTooLarge().status == 413
    assert TwNotFound().message == "That tweet doesn't exist, or it's private."


async def test_download_media_streams_under_the_cap(tmp_path):
    async with tw_upstream() as upstream:
        item = TwMedia(
            tweet_id=GIF_TWEET, media_index=0, author="a",
            tweet_url="https://x.com/a/status/1",
            mp4_url=f"{upstream.origin}/media/high.mp4",
            width=1, height=1, duration_ms=1000)
        path = await upstream.client.download_media(
            item, str(tmp_path), max_bytes=10_000_000)
        assert upstream.calls["media"] == ["high.mp4"]
    assert os.path.isfile(path)
    assert Path(path).read_bytes() == SILENT


async def test_download_media_over_the_cap_is_dropped(tmp_path):
    async with tw_upstream() as upstream:
        item = TwMedia(
            tweet_id=GIF_TWEET, media_index=0, author="a",
            tweet_url="https://x.com/a/status/1",
            mp4_url=f"{upstream.origin}/media/high.mp4",
            width=1, height=1, duration_ms=1000)
        with pytest.raises(TwMediaTooLarge):
            await upstream.client.download_media(
                item, str(tmp_path), max_bytes=100)
    assert list(tmp_path.iterdir()) == []


async def test_download_media_refuses_a_redirect_off_the_allowlist(tmp_path):
    async with tw_upstream() as upstream:
        item = TwMedia(
            tweet_id=GIF_TWEET, media_index=0, author="a",
            tweet_url="https://x.com/a/status/1",
            mp4_url=f"{upstream.origin}/media/redirect-high.mp4",
            width=1, height=1, duration_ms=1000)
        with pytest.raises(TwUnavailable):
            await upstream.client.download_media(
                item, str(tmp_path), max_bytes=10_000_000)
    # the redirect was never followed: only the first hop was requested
    assert upstream.calls["media"] == ["redirect-high.mp4"]
    assert list(tmp_path.iterdir()) == []


# --- local probe -------------------------------------------------------------

def test_probe_has_audio_classifies_the_committed_media():
    if shutil.which("ffprobe") is None:
        pytest.skip("ffprobe is not installed")
    assert tw_download.probe_has_audio(
        str(FIXTURES / "silent.mp4")) is False
    assert tw_download.probe_has_audio(
        str(FIXTURES / "audio.mp4")) is True


def test_probe_has_audio_raises_probe_error_on_unreadable_media(tmp_path):
    with pytest.raises(tw_download.ProbeError):
        tw_download.probe_has_audio(str(tmp_path / "nope.mp4"))


def test_status_stages_are_callables_with_the_elapsed_seconds():
    """`status_ticker` only calls callables; plain strings leak `{elapsed}`."""
    for _, replacement in tw_download._status_stages():
        assert callable(replacement)
        text = replacement(7)
        assert "{elapsed}" not in text
        assert "7s" in text


# --- name validation ---------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("  Funny   GIFs  ", ("Funny GIFs", None)),
    ("a", ("a", None)),
    ("x" * 40, ("x" * 40, None)),
    ("   ", (None, copy.GIF_PACK_NAME_EMPTY)),
    ("", (None, copy.GIF_PACK_NAME_EMPTY)),
    ("x" * 41, (None, copy.GIF_PACK_NAME_LONG)),
    ("bad\x00name", (None, copy.GIF_PACK_NAME_CONTROL)),
])
def test_clean_name(raw, expected):
    assert tw_download._clean_name(raw) == expected


# --- cruds (every query scoped by tg_id) ------------------------------------

def _make_gif(db, tg_id, n, *, pack_id=None, file_id=None):
    return gif_cruds.upsert_gif(
        db, tg_id, tweet_id=f"tweet-{n}", media_index=0,
        tweet_url=f"https://x.com/a/status/{n}",
        author="a", file_id=file_id or f"F{n}", pack_id=pack_id)


def test_create_pack_is_case_insensitively_unique(db, tw_user):
    first = gif_cruds.create_pack(db, tw_user, "Cats")
    assert first is not None
    assert gif_cruds.create_pack(db, tw_user, "cats") is None
    assert gif_cruds.find_pack(db, tw_user, "CATS").id == first.id
    other = tw_user + 1
    try:
        assert gif_cruds.create_pack(db, other, "cats") is not None
    finally:
        db.query(GifPack).filter(GifPack.tg_id == other).delete(
            synchronize_session=False)
        db.commit()


def test_upsert_merges_only_the_given_fields(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Keep")
    row = _make_gif(db, tw_user, 1, pack_id=pack.id)
    gif_id = row.id
    row = gif_cruds.upsert_gif(
        db, tw_user, tweet_id="tweet-1", media_index=0,
        tweet_url="https://x.com/a/status/1", author="a")
    assert row.id == gif_id
    assert row.file_id == "F1"  # a re-send never clears the handle
    assert row.pack_id == pack.id  # nor a filed pack
    row = gif_cruds.upsert_gif(
        db, tw_user, tweet_id="tweet-1", media_index=0,
        tweet_url="https://x.com/a/status/1", pack_id=None)
    assert row.pack_id is None  # an explicit None means Unsorted


def test_list_gifs_is_newest_first_and_keyset_paged(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Paged")
    for n in range(1, 13):
        _make_gif(db, tw_user, n, pack_id=pack.id)
    first = gif_cruds.list_gifs(db, tw_user, pack.id, limit=10)
    assert [row.tweet_id for row in first] == [
        f"tweet-{n}" for n in range(12, 2, -1)]
    second = gif_cruds.list_gifs(
        db, tw_user, pack.id, limit=10, before_id=first[-1].id)
    assert [row.tweet_id for row in second] == ["tweet-2", "tweet-1"]
    assert gif_cruds.count_gifs(db, tw_user, pack.id) == 12


def test_pack_and_gif_queries_never_cross_users(db, tw_user):
    other = tw_user + 1
    pack = gif_cruds.create_pack(db, tw_user, "Mine")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    assert gif_cruds.get_pack(db, other, pack.id) is None
    assert gif_cruds.get_gif(db, other, gif.id) is None
    assert gif_cruds.set_gif_pack(db, other, gif.id, None) is False
    assert gif_cruds.delete_pack(db, other, pack.id) == (False, 0)
    assert gif_cruds.list_packs(db, other) == []
    assert gif_cruds.list_gifs(db, other, None, limit=10) == []
    assert gif_cruds.count_gifs(db, other, None) == 0


def test_set_gif_pack_refuses_a_pack_of_another_user(db, tw_user):
    other = tw_user + 1
    gif = _make_gif(db, tw_user, 1)
    foreign = gif_cruds.create_pack(db, other, "Foreign")
    try:
        assert gif_cruds.set_gif_pack(db, tw_user, gif.id, foreign.id) is False
        assert gif_cruds.get_gif(db, tw_user, gif.id).pack_id is None
    finally:
        db.query(GifPack).filter(GifPack.tg_id == other).delete(
            synchronize_session=False)
        db.commit()


def test_delete_pack_counts_and_cascades_its_gifs(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Gone")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    assert gif_cruds.delete_pack(db, tw_user, pack.id) == (True, 2)
    assert gif_cruds.get_pack(db, tw_user, pack.id) is None
    assert gif_cruds.count_gifs(db, tw_user, pack.id) == 0


def test_list_packs_with_counts(db, tw_user):
    first = gif_cruds.create_pack(db, tw_user, "b pack")
    second = gif_cruds.create_pack(db, tw_user, "A pack")
    _make_gif(db, tw_user, 1, pack_id=second.id)
    _make_gif(db, tw_user, 2, pack_id=second.id)
    assert gif_cruds.list_packs_with_counts(db, tw_user) == [
        (second, 2), (first, 0)]


def test_list_packs_has_no_cap_past_one_hundred(db, tw_user):
    """R8 sets no pack limit: a user with 101 packs keeps the tail."""
    db.add_all([GifPack(tg_id=tw_user, name=f"pack-{n:03d}")
                for n in range(101)])
    db.commit()

    packs = gif_cruds.list_packs(db, tw_user)
    assert len(packs) == 101
    assert packs[0].name == "pack-000"   # name ordering kept
    assert packs[-1].name == "pack-100"

    counted = gif_cruds.list_packs_with_counts(db, tw_user)
    assert len(counted) == 101
    assert counted[-1][0].name == "pack-100"

    # `/gifs` math sees every pack: 101 entries = 13 pages, the tail on 13.
    entries, pages, page = tw_packs._menu_state(tw_user, 13)
    assert pages == 13 and page == 13
    assert any("pack-100" in label for label, _ in entries)


# --- the walking skeleton ----------------------------------------------------

async def test_link_animation_new_pack_gifs_menu_and_send(tw_user):
    """U1 end to end: link -> animation + buttons -> + New pack -> name ->
    `/gifs` shows the pack -> Send re-sends the stored handle."""
    async with tw_upstream() as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
        bot = context.bot

        # status first, then the animation
        assert bot.sent_messages[0].text == copy.GIF_ACCEPTED
        assert len(bot.sent_animations) == 1
        animation = bot.sent_animations[0]
        assert animation.animation.file_id
        assert animation.caption == copy.GIF_CAPTION.format(
            author="shinya_dono")
        assert task.status == DONE
        assert task.note == "sent"
        assert bot.edits[-1].text == copy.GIF_SENT_COUNT.format(count=1)

        # the row is stored with the Telegram handle; its markup is the
        # GIF's own buttons
        row_callback = _find(bot.markup_edits[0].reply_markup, "gif:n:")
        gif_id = int(row_callback.rsplit(":", 1)[1])
        row = _db_call(gif_cruds.get_gif, tw_user, gif_id)
        assert row is not None and row.file_id == animation.animation.file_id
        assert _find(bot.markup_edits[0].reply_markup, "gif:menu") == "gif:menu"

        # + New pack -> the naming prompt + a pending card
        state = await tw_packs.on_gif_new(
            make_callback(f"gif:n:{row.id}", tg_id=tw_user), context)
        assert state == GIF_PACK_NAME_STATE
        assert tw_download.GIF_PACK_CARD_KEY in context.user_data
        prompt = bot.sent_messages[-1]
        assert copy.GIF_PACK_PROMPT in prompt.text
        assert _callbacks(prompt.reply_markup) == ["gif:cx", "nav:tasks",
                                                   "nav:home"]

        # the typed name creates the pack and files the GIF
        state = await tw_download.on_gif_name_text(
            make_text_update("  Funny   GIFs ", tg_id=tw_user), context)
        assert state == HOME_STATE
        assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
        assert bot.edits[-1].text == copy.GIF_PACK_SAVED.format(
            name="Funny GIFs")
        pack = _db_call(gif_cruds.find_pack, tw_user, "funny gifs")
        assert pack is not None
        filed = _db_call(gif_cruds.get_gif, tw_user, row.id)
        assert filed.pack_id == pack.id

        # `/gifs` lists it with the count
        await tw_packs.on_gifs_command(
            make_text_update("/gifs", tg_id=tw_user), context)
        menu = bot.sent_messages[-1]
        assert "Funny GIFs · 1" in menu.text
        assert _find(menu.reply_markup, "gif:p:") == f"gif:p:{pack.id}"

        # the pack card offers Send; Send re-sends the stored handle
        card = make_callback(f"gif:p:{pack.id}", tg_id=tw_user)
        await tw_packs.on_gif_pack_open(card, context)
        card_kwargs = card.callback_query.message.edit_text.await_args.kwargs
        assert _find(card_kwargs["reply_markup"], "gif:s:") == (
            f"gif:s:{pack.id}:0")

        before = len(bot.sent_animations)
        send = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
        await _tap_send(send, context)
        assert len(bot.sent_animations) == before + 1
        assert bot.animation_inputs[-1] == animation.animation.file_id
        assert send.callback_query.message.edit_text.await_args.kwargs[
            "text"] == copy.GIF_BATCH_SENT.format(count=1)


async def test_audio_tweet_gets_the_honest_no_gif_card(tw_user):
    async with tw_upstream(media={"high.mp4": AUDIO}) as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/u/status/{AUDIO_TWEET}",
            probe=lambda path: True)
        assert context.bot.sent_animations == []
        assert context.bot.edits[-1].text == copy.GIF_NOT_A_GIF
        assert task.status == DONE
        assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0


async def test_text_tweet_gets_the_no_gif_card(tw_user):
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/u/status/{TEXT_TWEET}")
        assert context.bot.sent_animations == []
        assert context.bot.edits[-1].text == copy.GIF_NOT_A_GIF


async def test_multi_gif_tweet_sends_every_silent_media(tw_user):
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/u/status/{MULTI_TWEET}")
        assert len(context.bot.sent_animations) == 2
        assert len(context.bot.markup_edits) == 2
        assert upstream.calls["media"] == ["high.mp4", "high.mp4"]
        # R2/U4: both deliveries count and each gets its own pack markup
        assert context.bot.edits[-1].text == copy.GIF_SENT_COUNT.format(
            count=2)
        for edit in context.bot.markup_edits:
            assert _gif_id(edit.reply_markup)
    rows = _db_call(gif_cruds.list_gifs, tw_user, None, limit=10)
    assert sorted(row.media_index for row in rows) == [0, 1]
    assert all(row.file_id for row in rows)


async def test_group_link_delivers_without_saving_or_pack_buttons(tw_user):
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user, chat_type="group",
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
        assert len(context.bot.sent_animations) == 1
        assert context.bot.sent_animations[0].reply_markup is None
        assert context.bot.markup_edits == []
        # the group status carries no Home/Tasks row either
        assert context.bot.edits[-1].reply_markup is None
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0


async def test_download_failure_is_counted_and_never_silent(tw_user):
    async with tw_upstream(media={}) as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
        assert context.bot.sent_animations == []
        assert context.bot.edits[-1].text == copy.GIF_FAILED
        assert task.status != DONE
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0


async def test_cancelled_task_sends_nothing(tw_user):
    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        url = f"https://x.com/u/status/{GIF_TWEET}"
        await tw_download.run_twitter_gif_download(
            make_link_update(url, tg_id=tw_user), context, url)
        task = get_registry(context).active_for(tw_user)[0]
        task.cancel_event.set()
        await task.worker
        assert context.bot.sent_animations == []
        assert context.bot.edits[-1].text == copy.GIF_CANCELLED


class _CancelAfterFirstAnimation(FakeBot):
    """Fake Telegram that trips the task's cancel flag after delivery 1."""

    def __init__(self):
        super().__init__()
        self.cancel_after_first = None

    async def send_animation(self, chat_id, animation=None, **kwargs):
        message = await super().send_animation(
            chat_id, animation=animation, **kwargs)
        if len(self.sent_animations) == 1 and self.cancel_after_first:
            self.cancel_after_first()
        return message


async def test_cancelling_between_two_media_stops_after_the_first(tw_user):
    """R4: media 1 is delivered, the flag is seen before media 2."""
    async with tw_upstream() as upstream:
        bot = _CancelAfterFirstAnimation()
        context = make_context(upstream.client, lambda path: False, bot=bot)
        url = f"https://x.com/u/status/{MULTI_TWEET}"
        await tw_download.run_twitter_gif_download(
            make_link_update(url, tg_id=tw_user), context, url)
        task = get_registry(context).active_for(tw_user)[0]
        bot.cancel_after_first = task.cancel_event.set
        await task.worker
        assert len(bot.sent_animations) == 1
        assert upstream.calls["media"] == ["high.mp4"]
        assert bot.edits[-1].text == copy.GIF_CANCELLED
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 1


class _CrashingClient:
    async def fetch_media(self, tweet_id):
        raise RuntimeError("boom")

    async def close(self):
        return None


async def test_worker_crash_still_ends_the_task(tw_user):
    """An unexpected error must not leave the task `running` in /tasks."""
    context = make_context(_CrashingClient(), lambda path: False)
    url = f"https://x.com/u/status/{GIF_TWEET}"
    await tw_download.run_twitter_gif_download(
        make_link_update(url, tg_id=tw_user), context, url)
    task = get_registry(context).active_for(tw_user)[0]
    await task.worker
    assert task.status == FAILED
    assert context.bot.edits[-1].text == copy.GIF_FAILED
    assert get_registry(context).active_for(tw_user) == []


async def test_invalid_link_id_is_refused_without_a_task(tw_user):
    context = make_context()
    update = make_link_update(
        f"https://x.com/u/status/{GIF_TWEET}", tg_id=tw_user)
    await tw_download.run_twitter_gif_download(
        update, context, "https://x.com/u/status/abc")
    assert update.effective_message.reply_text.await_args.args[0] == (
        copy.GIF_INVALID)
    assert get_registry(context).active_for(tw_user) == []


# --- the naming state --------------------------------------------------------

async def test_duplicate_name_keeps_the_prompt_and_the_card(db, tw_user):
    gif_cruds.create_pack(db, tw_user, "Cats")
    gif = _make_gif(db, tw_user, 1)
    context = make_context()
    context.user_data[tw_download.GIF_PACK_CARD_KEY] = {
        "kind": "new", "gif_id": gif.id, "prompt": (tw_user, 900)}
    state = await tw_download.on_gif_name_text(
        make_text_update("CATS", tg_id=tw_user), context)
    assert state == GIF_PACK_NAME_STATE
    assert tw_download.GIF_PACK_CARD_KEY in context.user_data
    assert context.bot.edits[-1].text == copy.GIF_PACK_NAME_TAKEN.format(
        name="Cats")


async def test_a_failed_filing_leaves_no_orphan_pack(db, tw_user, monkeypatch):
    row = _make_gif(db, tw_user, 1)
    context = make_context()
    card = {"kind": "new", "gif_id": row.id, "prompt": (tw_user, 900)}
    monkeypatch.setattr(gif_cruds, "set_gif_pack", lambda *args, **kwargs: False)
    update = make_text_update("Orphan", tg_id=tw_user)
    assert await tw_download._complete_name(update, context, card) is False
    assert gif_cruds.find_pack(db, tw_user, "Orphan") is None


async def test_expired_name_prompt_answers_honestly(tw_user):
    context = make_context()
    update = make_text_update("Cats", tg_id=tw_user)
    state = await tw_download.on_gif_name_text(update, context)
    assert state == HOME_STATE
    assert update.effective_message.reply_text.await_args.args[0] == (
        copy.GIF_PACK_NAME_EXPIRED)
    assert context.bot.edits == []


async def test_group1_name_fallback_finishes_a_pending_card(db, tw_user):
    gif = _make_gif(db, tw_user, 1)
    context = make_context()
    context.user_data[tw_download.GIF_PACK_CARD_KEY] = {
        "kind": "new", "gif_id": gif.id, "prompt": (tw_user, 900)}
    # a user who never sent /start: no conversation state, the group-1
    # text handler owns the name
    await tw_download.on_gif_name_fallback(
        make_text_update("From group1", tg_id=tw_user), context)
    pack = _db_call(gif_cruds.find_pack, tw_user, "from group1")
    assert pack is not None
    assert _db_call(gif_cruds.get_gif, tw_user, gif.id).pack_id == pack.id
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data


async def test_group1_name_fallback_is_silent_without_a_card(tw_user):
    context = make_context()
    await tw_download.on_gif_name_fallback(
        make_text_update("hello", tg_id=tw_user), context)
    assert context.bot.sent_messages == []
    assert context.bot.edits == []


async def test_cancel_command_clears_the_card_and_is_otherwise_silent(tw_user):
    context = make_context()
    context.user_data[tw_download.GIF_PACK_CARD_KEY] = {
        "kind": "new", "gif_id": 1, "prompt": (tw_user, 900)}
    await tw_download.on_gif_cancel_command(
        make_text_update("/cancel", tg_id=tw_user), context)
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert context.bot.edits[-1].text == copy.GIF_PACK_CANCELLED

    quiet = make_context()
    await tw_download.on_gif_cancel_command(
        make_text_update("/cancel", tg_id=tw_user), quiet)
    assert quiet.bot.edits == []


async def test_gif_cancel_callback_returns_home(tw_user):
    context = make_context()
    context.user_data[tw_download.GIF_PACK_CARD_KEY] = {
        "kind": "new", "gif_id": 1, "prompt": (tw_user, 900)}
    state = await tw_download.on_gif_cancel(
        make_callback("gif:cx", tg_id=tw_user), context)
    assert state == HOME_STATE
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert context.bot.edits[-1].text == copy.GIF_PACK_CANCELLED


async def test_link_handoff_drops_the_card_and_dispatches(monkeypatch,
                                                          tw_user):
    calls = []

    async def fake_handle_link(update, context):
        calls.append("dispatched")

    monkeypatch.setattr(dispatch, "handle_link", fake_handle_link)
    context = make_context()
    context.user_data[tw_download.GIF_PACK_CARD_KEY] = {
        "kind": "new", "gif_id": 1, "prompt": (tw_user, 900)}
    state = await tw_download.on_gif_link_handoff(
        make_link_update(f"https://x.com/u/status/{GIF_TWEET}",
                         tg_id=tw_user), context)
    assert state == HOME_STATE
    assert calls == ["dispatched"]
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data


# --- trust boundary ----------------------------------------------------------

async def test_pre_start_group1_path_paste_new_pack_name(tw_user):
    """A user who never sent /start: the REGISTERED group-1 handlers carry
    paste -> animation -> + New pack -> typed name."""
    import main
    from telegram.ext import (
        ApplicationBuilder,
        CallbackQueryHandler,
        MessageHandler,
    )

    app = ApplicationBuilder().token(settings.TOKEN).build()
    main.register_handlers(app)
    group1 = app.handlers[1]

    def unwrap(handler):
        return getattr(handler.callback, "_harzad_guarded", handler.callback)

    link = next(
        h for h in group1
        if isinstance(h, MessageHandler)
        and isinstance(h.filters, dispatch.MediaUrlFilter))
    new_pack = next(
        h for h in group1
        if isinstance(h, CallbackQueryHandler)
        and unwrap(h) is tw_packs.on_gif_new)
    fallback = next(
        h for h in group1
        if isinstance(h, MessageHandler)
        and unwrap(h) is tw_download.on_gif_name_fallback)

    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        await unwrap(link)(
            make_link_update(f"https://x.com/u/status/{GIF_TWEET}",
                             tg_id=tw_user), context)
        task = get_registry(context).active_for(tw_user)[0]
        await task.worker
        callback = _find(context.bot.markup_edits[0].reply_markup,
                         "gif:n:")
        gif_id = int(callback.rsplit(":", 1)[1])
        assert await unwrap(new_pack)(
            make_callback(f"gif:n:{gif_id}", tg_id=tw_user), context) == (
                GIF_PACK_NAME_STATE)
        await unwrap(fallback)(
            make_text_update("Group1 pack", tg_id=tw_user), context)

    assert _db_call(gif_cruds.find_pack, tw_user, "group1 pack") is not None


async def test_gifs_command_in_a_group_gets_the_private_line(tw_user):
    context = make_context()
    update = make_text_update("/gifs", tg_id=tw_user, chat_type="group")
    await tw_packs.on_gifs_command(update, context)
    assert update.effective_message.reply_text.await_args.args[0] == (
        copy.GIF_PRIVATE_ONLY)
    assert context.bot.sent_messages == []


@pytest.mark.parametrize("data", ["gif:menu", "gif:p:0", "gif:s:0:0",
                                  "gif:n:1", "gif:cx"])
async def test_pack_callbacks_in_a_group_only_toast(data, tw_user):
    context = make_context()
    handler = {
        "gif:menu": tw_packs.on_gif_menu,
        "gif:p:0": tw_packs.on_gif_pack_open,
        "gif:s:0:0": tw_packs.on_gif_send,
        "gif:n:1": tw_packs.on_gif_new,
        "gif:cx": tw_download.on_gif_cancel,
    }[data]
    update = make_callback(data, tg_id=tw_user, chat_type="group")
    assert await handler(update, context) is None
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_PRIVATE)
    assert context.bot.sent_messages == []
    assert context.bot.edits == []


async def test_a_foreign_pack_is_a_pack_not_found_toast(db, tw_user):
    other = tw_user + 1
    foreign = gif_cruds.create_pack(db, other, "Theirs")
    try:
        context = make_context()
        update = make_callback(f"gif:p:{foreign.id}", tg_id=tw_user)
        await tw_packs.on_gif_pack_open(update, context)
        assert update.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_PACK_NOT_FOUND)
        assert context.bot.edits == []
    finally:
        gif_cruds.delete_pack(db, other, foreign.id)


async def test_unknown_gif_cannot_start_a_naming_prompt(tw_user):
    context = make_context()
    update = make_callback("gif:n:424242", tg_id=tw_user)
    assert await tw_packs.on_gif_new(update, context) is None
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_NOT_FOUND)
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data


# --- menu, batching, escaping ------------------------------------------------

async def test_menu_without_gifs_is_the_empty_state(tw_user):
    context = make_context()
    await tw_packs.on_gifs_command(
        make_text_update("/gifs", tg_id=tw_user), context)
    menu = context.bot.sent_messages[-1]
    assert menu.text == f"{copy.GIF_MENU_TITLE}\n\n{copy.GIF_MENU_EMPTY}"
    assert _callbacks(menu.reply_markup) == ["nav:tasks", "nav:home"]


async def test_menu_lists_packs_and_the_unsorted_bucket(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Named")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2)  # Unsorted
    context = make_context()
    await tw_packs.on_gifs_command(
        make_text_update("/gifs", tg_id=tw_user), context)
    menu = context.bot.sent_messages[-1]
    assert "Named · 1" in menu.text
    assert "Unsorted · 1" in menu.text
    assert _find(menu.reply_markup, "gif:p:0") == "gif:p:0"


async def test_home_gif_entry_opens_the_menu_and_a_group_tap_toasts(db,
                                                                    tw_user):
    """R16: Home's `🎞 GIF packs` opens the first `/gifs` page in place
    (Back to Home is the menu's own Home row); a group tap only toasts."""
    packs = [gif_cruds.create_pack(db, tw_user, f"P{n}") for n in range(9)]
    context = make_context()

    update = make_callback("gif:menu", tg_id=tw_user)
    await tw_packs.on_gif_menu(update, context)

    kwargs = update.callback_query.message.edit_text.await_args.kwargs
    assert copy.GIF_MENU_PAGE.format(page=1, pages=2) in kwargs["text"]
    assert _menu_pack_buttons(kwargs["reply_markup"]) == [
        f"gif:p:{pack.id}" for pack in packs[:8]]
    assert _find(kwargs["reply_markup"], "gif:pl:") == "gif:pl:2"
    assert "nav:home" in _callbacks(kwargs["reply_markup"])
    assert update.callback_query.answer.await_args.args == ()

    group = make_callback("gif:menu", tg_id=tw_user, chat_type="group")
    await tw_packs.on_gif_menu(group, context)
    assert group.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_PRIVATE)
    assert group.callback_query.message.edit_text.await_args is None


async def test_twelve_gifs_are_sent_ten_then_two(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Big")
    for n in range(1, 13):
        _make_gif(db, tw_user, n, pack_id=pack.id)
    context = make_context()

    first = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(first, context)
    assert len(context.bot.sent_animations) == 10
    summary = first.callback_query.message.edit_text.await_args.kwargs
    assert summary["text"] == copy.GIF_BATCH_SENT.format(count=10)
    next_cb = _find(summary["reply_markup"], "gif:s:")
    first_batch = set(context.bot.animation_inputs)

    second = make_callback(next_cb, tg_id=tw_user)
    await _tap_send(second, context)
    assert len(context.bot.sent_animations) == 12
    second_batch = set(context.bot.animation_inputs[10:])
    assert not first_batch & second_batch
    assert second.callback_query.message.edit_text.await_args.kwargs[
        "text"] == copy.GIF_BATCH_SENT.format(count=2)
    assert "gif:s:" not in _callbacks(
        second.callback_query.message.edit_text.await_args.kwargs[
            "reply_markup"])


async def test_send_with_no_more_rows_toasts_and_shows_the_empty_card(
        db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Empty")
    context = make_context()
    update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_NO_MORE)
    assert context.bot.sent_animations == []
    assert context.bot.edits == []
    assert update.callback_query.message.edit_text.await_args.kwargs[
        "text"].endswith(copy.GIF_PACK_EMPTY)


async def test_a_stale_next_page_does_not_show_the_empty_pack_card(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Two")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    oldest = gif_cruds.list_gifs(db, tw_user, pack.id, limit=10)[-1].id
    context = make_context()
    update = make_callback(f"gif:s:{pack.id}:{oldest}", tg_id=tw_user)
    await _tap_send(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_NO_MORE)
    kwargs = update.callback_query.message.edit_text.await_args.kwargs
    assert copy.GIF_NO_OLDER in kwargs["text"]
    assert copy.GIF_PACK_EMPTY not in kwargs["text"]
    callbacks = _callbacks(kwargs["reply_markup"])
    assert f"gif:p:{pack.id}" in callbacks
    assert not any(callback.startswith("gif:s:") for callback in callbacks)


async def test_pack_names_are_escaped_in_cards_and_ok_in_buttons(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "<b>&Co")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()
    await tw_packs.on_gifs_command(
        make_text_update("/gifs", tg_id=tw_user), context)
    menu = context.bot.sent_messages[-1]
    assert "&lt;b&gt;&amp;Co · 1" in menu.text
    assert "<b>&Co" not in menu.text

    card = make_callback(f"gif:p:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_pack_open(card, context)
    assert "&lt;b&gt;&amp;Co" in (
        card.callback_query.message.edit_text.await_args.kwargs["text"])
    markup = card.callback_query.message.edit_text.await_args.kwargs[
        "reply_markup"]
    assert "<b>&Co" not in _labels(markup)  # the card is actions, not name
    assert any("<b>&Co" in label for label in _labels(  # labels stay literal
        tw_download._pack_markup(tw_user, gif.id, pack.id)))

    rename = make_callback(f"gif:r:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_rename(rename, context)
    prompt = context.bot.sent_messages[-1]
    assert "&lt;b&gt;&amp;Co" in prompt.text
    assert "<b>&Co" not in prompt.text

    delete = make_callback(f"gif:d:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_delete(delete, context)
    assert "&lt;b&gt;&amp;Co" in (
        delete.callback_query.message.edit_text.await_args.kwargs["text"])


def test_captions_escape_the_author():
    assert tw_download._caption("<b>&") == "🎞 GIF from @&lt;b&gt;&amp;"
    assert tw_download._caption("") == "🎞 GIF from @X"


def test_every_gif_callback_fits_the_64_byte_budget():
    pack_id = 9_223_372_036_854_775_807
    long_pack = SimpleNamespace(id=pack_id, name="x" * 40)
    markups = [
        keyboards.gif_menu_keyboard([("x" * 47, f"gif:p:{pack_id}")],
                                    page=2, pages=9),
        keyboards.gif_pack_card_keyboard(pack_id, 1),
        keyboards.gif_pack_detail_keyboard(pack_id, 1),
        keyboards.gif_batch_keyboard(pack_id, pack_id, True),
        keyboards.gif_new_keyboard(pack_id),
        keyboards.gif_name_prompt_keyboard(),
        keyboards.gif_pack_keyboard(pack_id, [long_pack] * 6, pack_id, True),
        keyboards.gif_picker_keyboard(pack_id, [long_pack] * 6, pack_id, 2, 2),
        keyboards.gif_remove_keyboard(pack_id),
        keyboards.gif_delete_confirm_keyboard(pack_id),
    ]
    for keyboard in markups:
        for callback in _callbacks(keyboard):
            assert len(callback.encode()) <= 64


# --- U2: existing packs, moving, repeat links --------------------------------

async def test_delivery_markup_lists_existing_packs(db, tw_user):
    first = gif_cruds.create_pack(db, tw_user, "A")
    second = gif_cruds.create_pack(db, tw_user, "B")
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
    markup = context.bot.markup_edits[0].reply_markup
    gif_id = _gif_id(markup)
    assert _pack_buttons(markup) == [
        f"gif:a:{gif_id}:{first.id}",
        f"gif:a:{gif_id}:{second.id}",
    ]
    assert _find(markup, "gif:n:") == f"gif:n:{gif_id}"
    assert "More" not in " ".join(_labels(markup))
    assert "✓" not in " ".join(_labels(markup))  # still Unsorted


async def test_pack_tap_files_and_refreshes_the_original_markup(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
    row = _db_call(gif_cruds.get_gif, tw_user,
                   _gif_id(context.bot.markup_edits[0].reply_markup))
    assert row.pack_id is None and row.chat_id and row.message_id

    tapped = _message(row.message_id, tg_id=tw_user)
    update = make_callback(f"gif:a:{row.id}:{pack.id}", tg_id=tw_user,
                           message=tapped)
    assert await tw_packs.on_gif_add(update, context) is None
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_SAVED.format(name="A"))
    assert tapped.edit_text.await_count == 0  # an animation takes markup only

    filed = _db_call(gif_cruds.get_gif, tw_user, row.id)
    assert filed.pack_id == pack.id
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id).updated_on is not None

    refresh = context.bot.markup_edits[-1]
    assert (refresh.chat_id, refresh.message_id) == (row.chat_id, row.message_id)
    assert "✓ A" in _labels(refresh.reply_markup)
    assert f"gif:a:{row.id}:{pack.id}" in _pack_buttons(refresh.reply_markup)


async def test_moving_a_gif_balances_counts_and_keeps_one_row(db, tw_user):
    source = gif_cruds.create_pack(db, tw_user, "A")
    target = gif_cruds.create_pack(db, tw_user, "B")
    one = _make_gif(db, tw_user, 1, pack_id=source.id)
    _make_gif(db, tw_user, 2, pack_id=source.id)
    context = make_context()
    update = make_callback(f"gif:a:{one.id}:{target.id}", tg_id=tw_user)
    await tw_packs.on_gif_add(update, context)

    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_SAVED.format(name="B"))
    assert _db_call(gif_cruds.get_gif, tw_user, one.id).pack_id == target.id
    assert _db_call(gif_cruds.count_gifs, tw_user, source.id) == 1
    assert _db_call(gif_cruds.count_gifs, tw_user, target.id) == 1
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0
    # one row per (user, tweet, media): the move never duplicates
    assert _db_call(gif_cruds.find_gif, tw_user, "tweet-1", 0).id == one.id
    assert _db_call(gif_cruds.find_gif, tw_user, "tweet-1", 0).pack_id == (
        target.id)
    # a row with no stored message ref cannot be refreshed, and is not
    assert context.bot.markup_edits == []


async def test_tapping_the_current_pack_only_toasts(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()
    update = make_callback(f"gif:a:{gif.id}:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_add(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_ALREADY.format(name="A"))
    assert _db_call(gif_cruds.get_gif, tw_user, gif.id).pack_id == pack.id
    assert context.bot.markup_edits == []


async def test_the_zero_pack_payload_moves_the_gif_to_unsorted(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()
    update = make_callback(f"gif:a:{gif.id}:0", tg_id=tw_user)
    await tw_packs.on_gif_add(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_SAVED.format(name=copy.GIF_UNSORTED))
    assert _db_call(gif_cruds.get_gif, tw_user, gif.id).pack_id is None
    assert _db_call(gif_cruds.count_gifs, tw_user, pack.id) == 0


async def test_a_filed_gif_offers_unsorted_and_can_go_back(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
    row = _db_call(gif_cruds.get_gif, tw_user,
                   _gif_id(context.bot.markup_edits[0].reply_markup))
    file_update = make_callback(
        f"gif:a:{row.id}:{pack.id}", tg_id=tw_user,
        message=_message(row.message_id, tg_id=tw_user))
    await tw_packs.on_gif_add(file_update, context)
    refreshed = context.bot.markup_edits[-1].reply_markup
    assert "✓ A" in _labels(refreshed)
    # the Unsorted entry must be reachable from the animation itself
    assert f"gif:a:{row.id}:0" in _pack_buttons(refreshed)

    unfile = make_callback(
        f"gif:a:{row.id}:0", tg_id=tw_user,
        message=_message(row.message_id, tg_id=tw_user))
    await tw_packs.on_gif_add(unfile, context)
    assert unfile.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_SAVED.format(name=copy.GIF_UNSORTED))
    assert _db_call(gif_cruds.get_gif, tw_user, row.id).pack_id is None


async def test_the_tapped_animation_wins_over_a_newer_duplicate(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    url = f"https://x.com/shinya_dono/status/{GIF_TWEET}"
    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        for _ in range(2):
            await tw_download.run_twitter_gif_download(
                make_link_update(url, tg_id=tw_user), context, url)
            task = get_registry(context).active_for(tw_user)[0]
            await task.worker
    row = _db_call(gif_cruds.find_gif, tw_user, GIF_TWEET, 0)
    animations = context.bot.sent_animations
    assert len(animations) == 2
    assert row.message_id == animations[1].message_id  # newest ref

    first = SimpleNamespace(
        chat_id=animations[0].chat_id, message_id=animations[0].message_id,
        animation=SimpleNamespace(file_id="F"), edit_text=AsyncMock())
    update = make_callback(
        f"gif:a:{row.id}:{pack.id}", tg_id=tw_user, message=first)
    await tw_packs.on_gif_add(update, context)
    assert first.edit_text.await_count == 0
    assert context.bot.markup_edits[-1].message_id == animations[0].message_id
    stored = _db_call(gif_cruds.get_gif, tw_user, row.id)
    assert stored.pack_id == pack.id
    assert stored.message_id == animations[0].message_id


async def test_the_picker_pages_in_place(db, tw_user):
    packs = [gif_cruds.create_pack(db, tw_user, f"P{i}") for i in range(1, 8)]
    gif = _make_gif(db, tw_user, 1)
    context = make_context()
    picker = SimpleNamespace(
        chat_id=tw_user, message_id=901, text="picker",
        edit_text=AsyncMock(), reply_text=AsyncMock())
    update = make_callback(f"gif:k:{gif.id}:2", tg_id=tw_user,
                           message=picker)
    await tw_packs.on_gif_pick(update, context)
    assert picker.edit_text.await_count == 1
    assert context.bot.sent_messages == []
    assert _find(picker.edit_text.await_args.kwargs["reply_markup"],
                 "gif:a:") == f"gif:a:{gif.id}:{packs[6].id}"


async def test_more_opens_the_picker_and_files_from_it(db, tw_user):
    packs = [gif_cruds.create_pack(db, tw_user, f"P{i}") for i in range(1, 9)]
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
    markup = context.bot.markup_edits[0].reply_markup
    gif_id = _gif_id(markup)
    assert _pack_buttons(markup) == [
        f"gif:a:{gif_id}:{pack.id}" for pack in packs[:6]]
    more = _find(markup, "gif:k:")
    assert more == f"gif:k:{gif_id}:2"

    pick = make_callback(more, tg_id=tw_user, message=_message(
        context.bot.sent_animations[0].message_id, tg_id=tw_user))
    await tw_packs.on_gif_pick(pick, context)
    picker = context.bot.sent_messages[-1]
    assert copy.GIF_PICK_PAGE.format(page=2, pages=2) in picker.text
    assert _pack_buttons(picker.reply_markup) == [
        f"gif:a:{gif_id}:{packs[6].id}", f"gif:a:{gif_id}:{packs[7].id}"]

    tapped = _message(picker.message_id, tg_id=tw_user)
    tap = make_callback(f"gif:a:{gif_id}:{packs[7].id}", tg_id=tw_user,
                        message=tapped)
    await tw_packs.on_gif_add(tap, context)
    assert _db_call(gif_cruds.get_gif, tw_user, gif_id).pack_id == packs[7].id
    assert tapped.edit_text.await_args.args[0] == (
        copy.GIF_PACK_SAVED.format(name="P8"))
    # the confirmation drops the picker keys: a second tap cannot move it
    assert not any(
        cb.startswith("gif:a:")
        for cb in _callbacks(tapped.edit_text.await_args.kwargs["reply_markup"]))
    # the animation's own markup is refreshed from its stored refs (the
    # filed pack is beyond the six inline keys, so no ✓ there yet)
    refreshed = context.bot.markup_edits[-1]
    assert (refreshed.chat_id, refreshed.message_id) == (
        context.bot.sent_animations[0].chat_id,
        context.bot.sent_animations[0].message_id)
    assert f"gif:k:{gif_id}:2" in _callbacks(refreshed.reply_markup)
    # the picker's next page marks the pack the GIF now sits in
    again = make_callback(f"gif:k:{gif_id}:2", tg_id=tw_user,
                          message=_message(picker.message_id, tg_id=tw_user))
    await tw_packs.on_gif_pick(again, context)
    assert "✓ P8" in _labels(context.bot.sent_messages[-1].reply_markup)


async def test_repeat_link_resends_the_stored_file_without_a_media_get(
        db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "Keep")
    url = f"https://x.com/shinya_dono/status/{GIF_TWEET}"
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(upstream.client, tg_id=tw_user, url=url)
        gif_id = _gif_id(context.bot.markup_edits[0].reply_markup)
        _db_call(gif_cruds.set_gif_pack, tw_user, gif_id, pack.id)
        file_id = context.bot.sent_animations[0].animation.file_id
        assert upstream.calls["media"] == ["high.mp4"]

        # the same link again in a fresh process/context (same bot, so the
        # new message id proves the row's ref was refreshed)
        first_message_id = context.bot.sent_animations[0].message_id
        second = make_context(upstream.client, lambda path: False)
        second.bot = context.bot
        await dispatch.handle_link(
            make_link_update(url, tg_id=tw_user), second)
        task = get_registry(second).active_for(tw_user)[0]
        await task.worker
        assert upstream.calls["media"] == ["high.mp4"]  # no second media GET
        assert context.bot.animation_inputs[-1] == file_id
        assert task.status == DONE and task.note == "sent"
        resent_id = context.bot.sent_animations[-1].message_id
        assert resent_id != first_message_id

    row = _db_call(gif_cruds.find_gif, tw_user, GIF_TWEET, 0)
    assert row.pack_id == pack.id  # a filed GIF keeps its pack
    assert row.file_id == file_id
    assert _db_call(gif_cruds.count_gifs, tw_user, pack.id) == 1
    # the re-sent animation's message ref is the fresh one and its markup
    # shows the kept pack
    assert row.message_id == resent_id
    assert row.chat_id == tw_user
    assert context.bot.markup_edits[-1].message_id == resent_id
    assert "✓ Keep" in _labels(context.bot.markup_edits[-1].reply_markup)


async def test_a_row_without_a_handle_downloads_and_updates_in_place(
        db, tw_user):
    gif_cruds.upsert_gif(
        db, tw_user, tweet_id=GIF_TWEET, media_index=0,
        tweet_url=f"https://x.com/u/status/{GIF_TWEET}", author="a")
    assert gif_cruds.find_gif(db, tw_user, GIF_TWEET, 0).file_id is None
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
        assert upstream.calls["media"] == ["high.mp4"]  # downloaded normally
    row = _db_call(gif_cruds.find_gif, tw_user, GIF_TWEET, 0)
    assert row.file_id == context.bot.sent_animations[0].animation.file_id
    assert row.message_id == context.bot.sent_animations[0].message_id
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 1


@pytest.mark.parametrize("data,handler", [
    ("gif:a:1:1", "on_gif_add"),
    ("gif:k:1:2", "on_gif_pick"),
])
async def test_new_pack_callbacks_in_a_group_only_toast(data, handler,
                                                       tw_user):
    context = make_context()
    update = make_callback(data, tg_id=tw_user, chat_type="group")
    assert await getattr(tw_packs, handler)(update, context) is None
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_PRIVATE)
    assert context.bot.sent_messages == []
    assert context.bot.edits == []


async def test_a_foreign_gif_tap_changes_nothing(db, tw_user):
    other = tw_user + 1
    pack = gif_cruds.create_pack(db, other, "Theirs")
    try:
        gif = _make_gif(db, other, 1, pack_id=pack.id)
        context = make_context()
        update = make_callback(f"gif:a:{gif.id}:{pack.id}", tg_id=tw_user)
        await tw_packs.on_gif_add(update, context)
        assert update.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_NOT_FOUND)
        assert _db_call(gif_cruds.get_gif, other, gif.id).pack_id == pack.id
        assert context.bot.markup_edits == []

        pick = make_callback(f"gif:k:{gif.id}:2", tg_id=tw_user)
        await tw_packs.on_gif_pick(pick, context)
        assert pick.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_NOT_FOUND)
        assert context.bot.sent_messages == []
    finally:
        gif_cruds.delete_pack(db, other, pack.id)


async def test_numeric_pack_buttons_still_file_after_a_restart(db, tw_user):
    """A restart empties every in-memory store: only the digit payload and
    the DB row can still resolve the tap."""
    pack = gif_cruds.create_pack(db, tw_user, "After")
    async with tw_upstream() as upstream:
        context, _ = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
    markup = context.bot.markup_edits[0].reply_markup
    gif_id = _gif_id(markup)
    callback = f"gif:a:{gif_id}:{pack.id}"
    assert callback in _pack_buttons(markup)

    from bot.handlers.callbacks import shared_callback_specs

    handler = next(fn for pattern, fn in shared_callback_specs()
                   if pattern and re.match(pattern, callback))
    fresh = make_context()  # a brand-new process: no user_data, no tokens
    update = make_callback(
        callback, tg_id=tw_user,
        message=_message(_db_call(gif_cruds.get_gif, tw_user, gif_id
                                  ).message_id, tg_id=tw_user))
    await handler(update, fresh)
    assert _db_call(gif_cruds.get_gif, tw_user, gif_id).pack_id == pack.id


async def test_the_menu_pages_packs_eight_per_page(db, tw_user):
    packs = [gif_cruds.create_pack(db, tw_user, f"P{i:02d}")
             for i in range(1, 11)]
    context = make_context()
    await tw_packs.on_gifs_command(
        make_text_update("/gifs", tg_id=tw_user), context)
    menu = context.bot.sent_messages[-1]
    assert copy.GIF_MENU_PAGE.format(page=1, pages=2) in menu.text
    assert _menu_pack_buttons(menu.reply_markup) == [
        f"gif:p:{pack.id}" for pack in packs[:8]]
    next_cb = _find(menu.reply_markup, "gif:pl:")
    assert next_cb == "gif:pl:2"

    second = make_callback(next_cb, tg_id=tw_user)
    await tw_packs.on_gifs_page(second, context)
    kwargs = second.callback_query.message.edit_text.await_args.kwargs
    assert _menu_pack_buttons(kwargs["reply_markup"]) == [
        f"gif:p:{pack.id}" for pack in packs[8:]]
    assert copy.GIF_MENU_PAGE.format(page=2, pages=2) in kwargs["text"]
    assert "gif:pl:1" in _callbacks(kwargs["reply_markup"])  # back only
    assert "gif:pl:3" not in _callbacks(kwargs["reply_markup"])

    stale = make_callback("gif:pl:9", tg_id=tw_user)
    await tw_packs.on_gifs_page(stale, context)
    assert stale.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_STALE)
    assert copy.GIF_MENU_PAGE.format(page=2, pages=2) in (
        stale.callback_query.message.edit_text.await_args.kwargs["text"])


def test_pack_action_patterns_are_registered_most_specific_first():
    from bot.handlers.callbacks import shared_callback_specs

    specs = shared_callback_specs()
    order = [fn.__name__ for _, fn in specs]
    for name in ("on_gif_add", "on_gif_pick", "on_gifs_page"):
        assert order.index(name) < order.index("on_gif_menu")
    for payload, fn in (("gif:a:1:2", tw_packs.on_gif_add),
                        ("gif:k:1:2", tw_packs.on_gif_pick),
                        ("gif:pl:3", tw_packs.on_gifs_page),
                        ("gif:p:3", tw_packs.on_gif_pack_open),
                        ("gif:s:3:0", tw_packs.on_gif_send),
                        ("gif:n:3", tw_packs.on_gif_new),
                        ("gif:r:3", tw_packs.on_gif_rename),
                        ("gif:d:3", tw_packs.on_gif_delete),
                        ("gif:dc:3", tw_packs.on_gif_delete_confirm),
                        ("gif:x:3", tw_packs.on_gif_remove),
                        ("gif:menu", tw_packs.on_gif_menu),
                        ("gif:cx", tw_download.on_gif_cancel)):
        resolved = next(h for pattern, h in specs
                        if pattern and re.match(pattern, payload))
        assert resolved is fn, payload
    # the delete confirmation is registered before the delete prompt
    assert (order.index("on_gif_delete_confirm")
            < order.index("on_gif_delete"))
    assert order.index("on_gif_remove") < order.index("on_gif_menu")


# --- U3: pack management (rename / delete / remove) --------------------------

def _rename_card(context, pack_id):
    return context.user_data.get(tw_download.GIF_PACK_CARD_KEY) or {}


async def test_pack_detail_offers_send_rename_and_delete(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2)  # Unsorted
    context = make_context()

    card = make_callback(f"gif:p:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_pack_open(card, context)
    markup = card.callback_query.message.edit_text.await_args.kwargs[
        "reply_markup"]
    assert f"gif:s:{pack.id}:0" in _callbacks(markup)
    assert f"gif:r:{pack.id}" in _callbacks(markup)
    assert f"gif:d:{pack.id}" in _callbacks(markup)
    assert copy.BTN_GIF_RENAME in _labels(markup)
    assert copy.BTN_GIF_DELETE in _labels(markup)

    unsorted = make_callback("gif:p:0", tg_id=tw_user)
    await tw_packs.on_gif_pack_open(unsorted, context)
    markup = unsorted.callback_query.message.edit_text.await_args.kwargs[
        "reply_markup"]
    assert "gif:s:0:0" in _callbacks(markup)
    assert not any(cb.startswith(("gif:r:", "gif:d:"))
                   for cb in _callbacks(markup))


async def test_rename_flow_renames_everywhere(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    gif = gif_cruds.upsert_gif(
        db, tw_user, tweet_id=gif.tweet_id, media_index=0,
        tweet_url=gif.tweet_url, chat_id=tw_user, message_id=777)
    context = make_context()

    start = make_callback(f"gif:r:{pack.id}", tg_id=tw_user)
    assert await tw_packs.on_gif_rename(start, context) == GIF_PACK_NAME_STATE
    prompt = context.bot.sent_messages[-1]
    assert copy.GIF_RENAME_PROMPT.format(name="A") in prompt.text
    assert "gif:cx" in _callbacks(prompt.reply_markup)
    card = _rename_card(context, pack.id)
    assert card.get("kind") == "rename" and card.get("pack_id") == pack.id

    state = await tw_download.on_gif_name_text(
        make_text_update("B", tg_id=tw_user), context)
    assert state == HOME_STATE
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert any(edit.text == copy.GIF_PACK_RENAMED.format(name="B")
               for edit in context.bot.edits)
    assert _db_call(gif_cruds.find_pack, tw_user, "B").id == pack.id
    assert _db_call(gif_cruds.find_pack, tw_user, "A") is None

    # the pack card the Rename was tapped from and the delivered
    # animation's own keys are re-rendered with the new name
    card_edit = next(edit for edit in context.bot.edits
                     if (edit.text or "").startswith("🎞 <b>B</b>"))
    assert card_edit.message_id == start.callback_query.message.message_id
    refreshed = context.bot.markup_edits[-1]
    assert (refreshed.chat_id, refreshed.message_id) == (tw_user, 777)
    assert "✓ B" in _labels(refreshed.reply_markup)

    # the menu, the pack card and an animation's pack keys all read the
    # new name (labels render from the DB, so no stale A remains)
    await tw_packs.on_gifs_command(
        make_text_update("/gifs", tg_id=tw_user), context)
    menu = context.bot.sent_messages[-1]
    assert "B · 1" in menu.text and "A · 1" not in menu.text

    card_update = make_callback(f"gif:p:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_pack_open(card_update, context)
    assert "<b>B</b>" in (
        card_update.callback_query.message.edit_text.await_args.kwargs["text"])

    markup = tw_download._pack_markup(tw_user, gif.id, pack.id)
    assert "✓ B" in _labels(markup)
    assert f"gif:a:{gif.id}:{pack.id}" in _pack_buttons(markup)


async def test_a_second_prompt_retires_the_first(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()
    await tw_packs.on_gif_new(
        make_callback(f"gif:n:{gif.id}", tg_id=tw_user), context)
    first_prompt = context.bot.sent_messages[-1]
    await tw_packs.on_gif_rename(
        make_callback(f"gif:r:{pack.id}", tg_id=tw_user), context)
    retired = next(edit for edit in context.bot.edits
                   if edit.message_id == first_prompt.message_id)
    assert retired.text == copy.GIF_PACK_CANCELLED
    assert _rename_card(context, pack.id)["kind"] == "rename"


async def test_rename_errors_keep_the_prompt_and_the_card(db, tw_user):
    gif_cruds.create_pack(db, tw_user, "Cats")
    pack = gif_cruds.create_pack(db, tw_user, "A")
    context = make_context()
    await tw_packs.on_gif_rename(
        make_callback(f"gif:r:{pack.id}", tg_id=tw_user), context)

    cases = [
        ("", copy.GIF_PACK_NAME_EMPTY),
        ("x" * 41, copy.GIF_PACK_NAME_LONG),
        ("cats", copy.GIF_PACK_NAME_TAKEN.format(name="Cats")),
    ]
    for raw, expected in cases:
        state = await tw_download.on_gif_name_text(
            make_text_update(raw, tg_id=tw_user), context)
        assert state == GIF_PACK_NAME_STATE, raw
        assert tw_download.GIF_PACK_CARD_KEY in context.user_data
        assert context.bot.edits[-1].text == expected
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id).name == "A"


async def test_rename_cancel_command_callback_and_link_clear_the_card(
        monkeypatch, db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")

    async def fake_handle_link(update, context):
        return None

    monkeypatch.setattr(dispatch, "handle_link", fake_handle_link)

    async def start_card(context):
        await tw_packs.on_gif_rename(
            make_callback(f"gif:r:{pack.id}", tg_id=tw_user), context)
        assert tw_download.GIF_PACK_CARD_KEY in context.user_data

    context = make_context()
    await start_card(context)
    await tw_download.on_gif_cancel_command(
        make_text_update("/cancel", tg_id=tw_user), context)
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert context.bot.edits[-1].text == copy.GIF_PACK_CANCELLED

    context = make_context()
    await start_card(context)
    assert await tw_download.on_gif_cancel(
        make_callback("gif:cx", tg_id=tw_user), context) == HOME_STATE
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert context.bot.edits[-1].text == copy.GIF_PACK_CANCELLED

    context = make_context()
    await start_card(context)
    assert await tw_download.on_gif_link_handoff(
        make_link_update(f"https://x.com/u/status/{GIF_TWEET}",
                         tg_id=tw_user), context) == HOME_STATE
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data


async def test_group1_rename_fallback_finishes_a_pending_card(db, tw_user):
    """Pre-/start: the group-1 `gif:r` tap starts the rename and the
    group-1 text fallback finishes it."""
    import main
    from telegram.ext import (
        ApplicationBuilder,
        CallbackQueryHandler,
        MessageHandler,
    )

    pack = gif_cruds.create_pack(db, tw_user, "Old")
    app = ApplicationBuilder().token(settings.TOKEN).build()
    main.register_handlers(app)
    group1 = app.handlers[1]

    def unwrap(handler):
        return getattr(handler.callback, "_harzad_guarded", handler.callback)

    rename = next(
        h for h in group1
        if isinstance(h, CallbackQueryHandler)
        and unwrap(h) is tw_packs.on_gif_rename)
    fallback = next(
        h for h in group1
        if isinstance(h, MessageHandler)
        and unwrap(h) is tw_download.on_gif_name_fallback)

    context = make_context()
    assert await unwrap(rename)(
        make_callback(f"gif:r:{pack.id}", tg_id=tw_user), context) == (
            GIF_PACK_NAME_STATE)
    assert tw_download.GIF_PACK_CARD_KEY in context.user_data
    await unwrap(fallback)(
        make_text_update("Pre start", tg_id=tw_user), context)
    assert tw_download.GIF_PACK_CARD_KEY not in context.user_data
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id).name == "Pre start"


async def test_delete_confirmation_names_pack_and_count(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    context = make_context()

    ask = make_callback(f"gif:d:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_delete(ask, context)
    kwargs = ask.callback_query.message.edit_text.await_args.kwargs
    assert kwargs["text"] == copy.GIF_DELETE_CONFIRM.format(
        name="A", gifs="2 GIFs")
    assert f"gif:dc:{pack.id}" in _callbacks(kwargs["reply_markup"])
    assert f"gif:p:{pack.id}" in _callbacks(kwargs["reply_markup"])
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id) is not None

    confirm = make_callback(f"gif:dc:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_delete_confirm(confirm, context)
    assert confirm.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_PACK_DELETED)
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id) is None
    assert _db_call(gif_cruds.count_gifs, tw_user, pack.id) == 0
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0
    menu = confirm.callback_query.message.edit_text.await_args.kwargs
    assert copy.GIF_MENU_TITLE in menu["text"]
    assert copy.GIF_MENU_EMPTY in menu["text"]


async def test_delete_cancel_leaves_pack_and_rows(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    context = make_context()
    ask = make_callback(f"gif:d:{pack.id}", tg_id=tw_user)
    await tw_packs.on_gif_delete(ask, context)
    keep = _find(ask.callback_query.message.edit_text.await_args.kwargs[
        "reply_markup"], f"gif:p:{pack.id}")
    assert keep == f"gif:p:{pack.id}"
    back = make_callback(keep, tg_id=tw_user)
    await tw_packs.on_gif_pack_open(back, context)
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id) is not None
    assert _db_call(gif_cruds.count_gifs, tw_user, pack.id) == 2
    assert f"gif:dc:{pack.id}" not in _callbacks(
        back.callback_query.message.edit_text.await_args.kwargs[
            "reply_markup"])


async def test_foreign_or_group_delete_changes_nothing(db, tw_user):
    other = tw_user + 1
    pack = gif_cruds.create_pack(db, other, "Theirs")
    _make_gif(db, other, 1, pack_id=pack.id)
    try:
        context = make_context()
        ask = make_callback(f"gif:d:{pack.id}", tg_id=tw_user)
        await tw_packs.on_gif_delete(ask, context)
        assert ask.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_PACK_NOT_FOUND)
        confirm = make_callback(f"gif:dc:{pack.id}", tg_id=tw_user)
        await tw_packs.on_gif_delete_confirm(confirm, context)
        assert confirm.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_PACK_NOT_FOUND)
        assert context.bot.edits == []
        assert _db_call(gif_cruds.get_pack, other, pack.id) is not None
        assert _db_call(gif_cruds.count_gifs, other, pack.id) == 1

        for data, handler in ((f"gif:d:{pack.id}", tw_packs.on_gif_delete),
                              (f"gif:dc:{pack.id}",
                               tw_packs.on_gif_delete_confirm)):
            group = make_callback(data, tg_id=tw_user, chat_type="group")
            assert await handler(group, context) is None
            assert group.callback_query.answer.await_args.args[0] == (
                copy.TOAST_GIF_PRIVATE)
        assert context.bot.edits == []
        assert _db_call(gif_cruds.get_pack, other, pack.id) is not None
    finally:
        gif_cruds.delete_pack(db, other, pack.id)


async def test_remove_deletes_the_row_the_button_and_later_sends(
        db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    first = _make_gif(db, tw_user, 1, pack_id=pack.id)
    second = _make_gif(db, tw_user, 2, pack_id=pack.id)
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id).updated_on is None
    context = make_context()

    send = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(send, context)
    sent = context.bot.sent_animations
    assert len(sent) == 2
    by_file = {message.animation.file_id: message for message in sent}
    assert by_file[first.file_id].reply_markup is not None
    assert _callbacks(by_file[first.file_id].reply_markup) == [
        f"gif:x:{first.id}"]
    assert _callbacks(by_file[second.file_id].reply_markup) == [
        f"gif:x:{second.id}"]

    tapped = by_file[first.file_id]
    remove = make_callback(f"gif:x:{first.id}", tg_id=tw_user, message=tapped)
    assert await tw_packs.on_gif_remove(remove, context) is None
    assert remove.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_REMOVED)
    assert _db_call(gif_cruds.get_gif, tw_user, first.id) is None
    assert _db_call(gif_cruds.get_pack, tw_user, pack.id).updated_on is not None
    edit = context.bot.markup_edits[-1]
    assert (edit.chat_id, edit.message_id) == (
        tapped.chat_id, tapped.message_id)
    assert edit.reply_markup is None  # its only key was the Remove

    again = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(again, context)
    later = context.bot.sent_animations[2:]
    assert len(later) == 1
    assert later[0].animation.file_id == second.file_id


async def test_stale_remove_only_toasts(db, tw_user):
    pack = gif_cruds.create_pack(db, tw_user, "A")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()
    assert _db_call(gif_cruds.delete_gif, tw_user, gif.id) is True
    edited = len(context.bot.markup_edits)
    update = make_callback(f"gif:x:{gif.id}", tg_id=tw_user)
    await tw_packs.on_gif_remove(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_NOT_FOUND)
    assert len(context.bot.markup_edits) == edited


async def test_foreign_remove_changes_nothing(db, tw_user):
    other = tw_user + 1
    pack = gif_cruds.create_pack(db, other, "Theirs")
    try:
        gif = _make_gif(db, other, 1, pack_id=pack.id)
        context = make_context()
        update = make_callback(f"gif:x:{gif.id}", tg_id=tw_user)
        await tw_packs.on_gif_remove(update, context)
        assert update.callback_query.answer.await_args.args[0] == (
            copy.TOAST_GIF_NOT_FOUND)
        assert _db_call(gif_cruds.get_gif, other, gif.id) is not None
        assert context.bot.markup_edits == []
    finally:
        gif_cruds.delete_pack(db, other, pack.id)


# --- U4: batch delivery, resilience, edge media ------------------------------

def _pack_gif(db, tg_id, pack_id, n, *, file_id="DEAD", tweet_id=GIF_TWEET):
    """A pack row whose stored handle can be faked as dead at the wire."""
    return gif_cruds.upsert_gif(
        db, tg_id, tweet_id=tweet_id, media_index=0,
        tweet_url=f"https://x.com/u/status/{tweet_id}",
        author="shinya_dono", file_id=file_id, pack_id=pack_id)


async def test_the_next_batch_cursor_is_the_last_sent_id(db, tw_user):
    """R9: the summary carries `gif:s:<pack>:<last sent gif id>` (keyset
    cursor), not an index that an intervening removal could shift."""
    pack = gif_cruds.create_pack(db, tw_user, "Cursor")
    rows = {n: _make_gif(db, tw_user, n, pack_id=pack.id)
            for n in range(1, 13)}
    context = make_context()

    first = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(first, context)
    assert len(context.bot.sent_animations) == 10
    summary = first.callback_query.message.edit_text.await_args.kwargs
    # rows are newest-first: the tenth sent is tweet-3
    assert _find(summary["reply_markup"], "gif:s:") == (
        f"gif:s:{pack.id}:{rows[3].id}")
    assert summary["text"] == copy.GIF_BATCH_SENT.format(count=10)


async def test_a_removal_mid_batch_never_skips_or_repeats(db, tw_user):
    """R9: delete the cursor row AND an already-sent row between batches —
    the next keyset page still sends exactly the remaining two."""
    pack = gif_cruds.create_pack(db, tw_user, "Churn")
    rows = {n: _make_gif(db, tw_user, n, pack_id=pack.id)
            for n in range(1, 13)}
    context = make_context()

    first = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(first, context)
    assert context.bot.animation_inputs == [f"F{n}" for n in range(12, 2, -1)]
    next_cb = _find(first.callback_query.message.edit_text.await_args.kwargs[
        "reply_markup"], "gif:s:")
    assert next_cb == f"gif:s:{pack.id}:{rows[3].id}"

    # the cursor row itself is removed, plus one from the middle of the batch
    assert _db_call(gif_cruds.delete_gif, tw_user, rows[3].id) is True
    assert _db_call(gif_cruds.delete_gif, tw_user, rows[8].id) is True

    second = make_callback(next_cb, tg_id=tw_user)
    await _tap_send(second, context)
    assert context.bot.animation_inputs[10:] == ["F2", "F1"]
    assert second.callback_query.message.edit_text.await_args.kwargs[
        "text"] == copy.GIF_BATCH_SENT.format(count=2)
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == set()


async def test_a_stale_next_cursor_answers_no_more(db, tw_user):
    """R9: a Next whose cursor row was deleted answers "No more GIFs" with
    Back (the pack is not empty), and sends nothing."""
    pack = gif_cruds.create_pack(db, tw_user, "Stale")
    gif = _make_gif(db, tw_user, 1, pack_id=pack.id)
    assert _db_call(gif_cruds.delete_gif, tw_user, gif.id) is True
    context = make_context()

    update = make_callback(f"gif:s:{pack.id}:{gif.id}", tg_id=tw_user)
    await _tap_send(update, context)
    assert update.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_NO_MORE)
    kwargs = update.callback_query.message.edit_text.await_args.kwargs
    assert copy.GIF_NO_OLDER in kwargs["text"]
    assert copy.GIF_PACK_EMPTY not in kwargs["text"]
    callbacks = _callbacks(kwargs["reply_markup"])
    assert f"gif:p:{pack.id}" in callbacks
    assert not any(cb.startswith("gif:s:") for cb in callbacks)
    assert context.bot.sent_animations == []


async def test_flood_stops_the_batch_and_reports_seconds(db, tw_user):
    """R9: a RetryAfter stops the batch honestly — delivered count, wait
    seconds, and a Next cursor on the last delivered row."""
    pack = gif_cruds.create_pack(db, tw_user, "Flooded")
    rows = {n: _make_gif(db, tw_user, n, pack_id=pack.id)
            for n in range(1, 13)}
    context = make_context()
    context.bot.flood_after = 3
    context.bot.flood_seconds = 17

    update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    await _tap_send(update, context)
    assert len(context.bot.sent_animations) == 3
    kwargs = update.callback_query.message.edit_text.await_args.kwargs
    assert kwargs["text"] == copy.GIF_BATCH_FLOOD.format(
        seconds=17, sent=3, total=10)
    # resume at the last delivered row (tweet-10): the flooded row is
    # retried, never skipped
    assert _find(kwargs["reply_markup"], "gif:s:") == (
        f"gif:s:{pack.id}:{rows[10].id}")
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == set()


async def test_flood_summary_keeps_the_same_batch_failure_count(db, tw_user):
    """R9/R14: a dead handle before the flood stays visible in the summary;
    the flooded row is retried next, the already-failed row is skipped."""
    pack = gif_cruds.create_pack(db, tw_user, "Combo")
    _make_gif(db, tw_user, 1, pack_id=pack.id)          # F1, oldest
    alive = _make_gif(db, tw_user, 2, pack_id=pack.id)  # F2
    _pack_gif(db, tw_user, pack.id, 3)                  # DEAD, handled first
    context = make_context()
    context.bot.bad_file_ids = {"DEAD"}
    context.bot.flood_after = 1
    context.bot.flood_seconds = 9
    async with tw_upstream(media={}) as upstream:  # the re-fetch 404s
        context.application.bot_data["tw_client"] = upstream.client
        update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
        await _tap_send(update, context)
    assert len(context.bot.sent_animations) == 1
    text = update.callback_query.message.edit_text.await_args.kwargs["text"]
    assert text == copy.GIF_BATCH_FLOOD_PARTIAL.format(
        seconds=9, sent=1, total=3, failed=1)
    assert "9s" in text and "1 failed" in text

    # the cursor is the last handled row: the flooded F1 is retried, the
    # DEAD row above it is not
    summary = update.callback_query.message.edit_text.await_args.kwargs
    next_cb = _find(summary["reply_markup"], "gif:s:")
    assert next_cb == f"gif:s:{pack.id}:{alive.id}"
    context.bot.flood_after = None
    await _tap_send(make_callback(next_cb, tg_id=tw_user), context)
    assert context.bot.animation_inputs[-1] == "F1"
    assert context.bot.animation_inputs.count("DEAD") == 0


async def test_a_second_tap_while_sending_toasts_busy_and_sends_nothing(
        db, tw_user):
    """R9: a real two-tap race — the first tap's batch is still running
    (held mid-send) when the second tap arrives, so it only toasts and the
    gate is empty once the job finishes."""
    pack = gif_cruds.create_pack(db, tw_user, "Busy")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    context = make_context()
    gate = asyncio.Event()
    context.bot.send_gate = gate

    first = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    # wait_for: a fix that awaited the batch inline would block on the
    # gate forever, hanging the suite instead of failing it.
    first_job = await asyncio.wait_for(tw_packs.on_gif_send(first, context), 2)
    assert first_job is None  # never a Task: the conversation state stays put
    job = context.application.bot_data[tw_packs.GIF_JOBS_KEY][tw_user]
    await asyncio.sleep(0)  # let the job start and block on the first send
    assert not job.done()
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == {tw_user}

    second = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    assert await asyncio.wait_for(
        tw_packs.on_gif_send(second, context), 2) is None
    assert second.callback_query.answer.await_args.args[0] == (
        copy.TOAST_GIF_BUSY)
    assert len(copy.TOAST_GIF_BUSY) <= 64
    assert context.bot.sent_animations == []
    assert second.callback_query.message.edit_text.await_count == 0

    gate.set()
    await asyncio.wait_for(job, 2)
    assert len(context.bot.sent_animations) == 2  # exactly one batch
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == set()
    await asyncio.sleep(0)  # the done callback drops the task
    assert context.application.bot_data[tw_packs.GIF_JOBS_KEY] == {}


async def test_a_spawn_failure_releases_the_busy_gate(db, tw_user):
    """R9: task creation failing must not leave a dead gate — the job's
    own `finally` never runs, so `_spawn_job` releases it before raising."""
    pack = gif_cruds.create_pack(db, tw_user, "No loop")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    context = make_context()

    def boom(coro):
        raise RuntimeError("no running loop")

    context.application.create_task = boom
    update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
    with pytest.raises(RuntimeError):
        await tw_packs.on_gif_send(update, context)
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == set()
    assert context.application.bot_data.get(tw_packs.GIF_JOBS_KEY) in (None, {})

    del context.application.create_task  # the fallback loop works again
    await _tap_send(make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user), context)
    assert len(context.bot.sent_animations) == 1


async def test_a_second_tap_through_the_conversation_toasts_busy_and_stays_home(
        db, tw_user):
    """R9 through the REAL conversation wiring: `on_gif_send` rides the
    shared callback chain of `main_conversation_handler`, so its return
    value becomes the conversation state.

    A Task return would put the conversation in `PendingState`; while the
    batch runs `check_update` then matches only WAITING handlers (there
    are none), so the queued second tap never reaches `on_gif_send` —
    no busy toast, unanswered query, and every other update dropped.
    Here the first tap must leave the state at HOME_STATE, the second tap
    must be DELIVERED by the conversation and toast busy, and one batch
    must be the only thing sent.
    """
    from bot.conversations.main import main_conversation_handler

    pack = gif_cruds.create_pack(db, tw_user, "Conversation")
    _make_gif(db, tw_user, 1, pack_id=pack.id)
    _make_gif(db, tw_user, 2, pack_id=pack.id)
    context = make_context()
    gate = asyncio.Event()
    context.bot.send_gate = gate

    conv = main_conversation_handler()
    application = SimpleNamespace(
        bot=context.bot, bot_data=context.application.bot_data,
        create_task=asyncio.create_task)

    first = make_real_callback(f"gif:s:{pack.id}:0", tg_id=tw_user,
                               bot=context.bot, update_id=1)
    key = conv._get_key(first)
    conv._conversations[key] = HOME_STATE  # a user who already sent /start

    check = conv.check_update(first)
    assert check is not None
    await asyncio.wait_for(
        conv.handle_update(first, application, check, context), 2)
    assert conv._conversations[key] == HOME_STATE, (
        "the send handler must return None, not its job Task")

    for _ in range(100):  # let the job start and block on the first send
        if context.bot.send_attempts:
            break
        await asyncio.sleep(0)
    assert context.bot.send_attempts == 1
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == {tw_user}

    second = make_real_callback(f"gif:s:{pack.id}:0", tg_id=tw_user,
                                bot=context.bot, update_id=2)
    check = conv.check_update(second)
    assert check is not None, (
        "the conversation dropped the second tap (PendingState)")
    await asyncio.wait_for(
        conv.handle_update(second, application, check, context), 2)
    assert context.bot.answers[-1].text == copy.TOAST_GIF_BUSY
    assert context.bot.sent_animations == []

    gate.set()
    job = context.application.bot_data[tw_packs.GIF_JOBS_KEY][tw_user]
    await asyncio.wait_for(job, 2)
    assert len(context.bot.sent_animations) == 2  # exactly one batch
    assert context.application.bot_data[tw_packs.GIF_BUSY_KEY] == set()
    await asyncio.sleep(0)  # the done callback drops the task
    assert context.application.bot_data[tw_packs.GIF_JOBS_KEY] == {}
    assert conv._conversations[key] == HOME_STATE  # no PendingState left


async def test_a_broken_file_id_is_refetched_once_with_a_new_handle(
        db, tw_user):
    """R14: a rejected handle re-fetches the same media once, stores the
    fresh handle, and delivers it."""
    pack = gif_cruds.create_pack(db, tw_user, "Dead handle")
    gif = _pack_gif(db, tw_user, pack.id, 1)
    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        context.bot.bad_file_ids = {"DEAD"}
        update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
        await _tap_send(update, context)
        assert upstream.calls["media"] == ["high.mp4"]
        assert len(context.bot.sent_animations) == 1
        message = context.bot.sent_animations[0]
        assert _callbacks(message.reply_markup) == [f"gif:x:{gif.id}"]
    refreshed = _db_call(gif_cruds.get_gif, tw_user, gif.id)
    assert refreshed.file_id == message.animation.file_id != "DEAD"
    assert update.callback_query.message.edit_text.await_args.kwargs[
        "text"] == copy.GIF_BATCH_SENT.format(count=1)


async def test_a_second_file_id_failure_is_counted_not_retried(db, tw_user):
    """R14: the re-fetch is ONE attempt; a failing re-fetch is counted and
    the row keeps its old handle (no endless retry)."""
    pack = gif_cruds.create_pack(db, tw_user, "Still dead")
    gif = _pack_gif(db, tw_user, pack.id, 1)
    async with tw_upstream(media={}) as upstream:  # the media GET 404s
        context = make_context(upstream.client, lambda path: False)
        context.bot.bad_file_ids = {"DEAD"}
        update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
        await _tap_send(update, context)
        # exactly one re-fetch and one media request: no retry loop
        assert len(upstream.calls["tweets"]) == 1
        assert upstream.calls["media"] == ["high.mp4"]
    assert context.bot.sent_animations == []
    assert _db_call(gif_cruds.get_gif, tw_user, gif.id).file_id == "DEAD"
    assert update.callback_query.message.edit_text.await_args.kwargs[
        "text"] == copy.GIF_BATCH_PARTIAL.format(sent=0, total=1)


async def test_a_refetch_over_the_cap_is_counted_not_sent(
        db, tw_user, monkeypatch):
    """R14: the re-fetch honours the LIVE `GIF_MAX_BYTES` (patched here) —
    an over-cap media is a counted failure, never a send."""
    monkeypatch.setattr(tw_download, "GIF_MAX_BYTES", 100)
    pack = gif_cruds.create_pack(db, tw_user, "Cap")
    gif = _pack_gif(db, tw_user, pack.id, 1)
    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        context.bot.bad_file_ids = {"DEAD"}
        update = make_callback(f"gif:s:{pack.id}:0", tg_id=tw_user)
        await _tap_send(update, context)
        assert upstream.calls["media"] == ["high.mp4"]  # one re-fetch, then stop
    assert context.bot.sent_animations == []
    assert _db_call(gif_cruds.get_gif, tw_user, gif.id).file_id == "DEAD"
    assert update.callback_query.message.edit_text.await_args.kwargs[
        "text"] == copy.GIF_BATCH_PARTIAL.format(sent=0, total=1)


async def test_a_flood_stops_the_download_loop_after_one_send(tw_user):
    """R9/R14: a RetryAfter on the first media send stops the loop (no 429
    storm) and the status card states the wait seconds."""
    async with tw_upstream() as upstream:
        context = make_context(upstream.client, lambda path: False)
        context.bot.flood_after = 0
        context.bot.flood_seconds = 5
        url = f"https://x.com/u/status/{MULTI_TWEET}"
        await tw_download.run_twitter_gif_download(
            make_link_update(url, tg_id=tw_user), context, url)
        task = get_registry(context).active_for(tw_user)[0]
        await task.worker
        # the second media was never downloaded or attempted
        assert upstream.calls["media"] == ["high.mp4"]
        assert context.bot.send_attempts == 1
    assert context.bot.sent_animations == []
    assert context.bot.edits[-1].text == copy.GIF_MEDIA_FLOOD.format(
        seconds=5, sent=0, total=2)
    assert task.status == DONE and task.note == "partial"


async def test_all_media_over_the_cap_is_the_too_large_card(
        tw_user, monkeypatch):
    """R14: every media over MAX_SEND_MB -> too-large card, zero sends."""
    monkeypatch.setattr(tw_download, "GIF_MAX_BYTES", 100)
    async with tw_upstream() as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}")
        assert upstream.calls["media"] == ["high.mp4"]
    assert context.bot.sent_animations == []
    assert context.bot.edits[-1].text == copy.GIF_MEDIA_TOO_LARGE
    assert task.status == FAILED and task.note == "failed"
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0


async def test_every_probe_failure_is_the_unreadable_card(tw_user):
    """R14: ffprobe cannot read the media -> honest card, no row."""
    def broken_probe(path):
        raise tw_download.ProbeError("unreadable")

    async with tw_upstream() as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/shinya_dono/status/{GIF_TWEET}",
            probe=broken_probe)
    assert context.bot.sent_animations == []
    assert context.bot.edits[-1].text == copy.GIF_MEDIA_UNREADABLE
    assert task.status == FAILED
    assert _db_call(gif_cruds.count_gifs, tw_user, None) == 0


async def test_one_of_two_bad_media_still_sends_and_says_one_of_two(tw_user):
    """R14: a partial failure is counted in the summary, not the card."""
    probes = {"n": 0}

    def half_broken(path):
        probes["n"] += 1
        if probes["n"] == 1:
            raise tw_download.ProbeError("unreadable")
        return False

    async with tw_upstream() as upstream:
        context, task = await _run_pasted(
            upstream.client, tg_id=tw_user,
            url=f"https://x.com/u/status/{MULTI_TWEET}",
            probe=half_broken)
    assert len(context.bot.sent_animations) == 1
    assert context.bot.edits[-1].text == copy.GIF_PARTIAL.format(
        sent=1, total=2)
    assert task.status == DONE and task.note == "partial"
    # only the delivered media got a row
    rows = _db_call(gif_cruds.list_gifs, tw_user, None, limit=10)
    assert [row.media_index for row in rows] == [1]


# --- wiring ------------------------------------------------------------------

def test_main_registers_the_gif_surface():
    from telegram.ext import (
        ApplicationBuilder,
        CommandHandler,
        ConversationHandler,
        MessageHandler,
    )
    import main

    app = ApplicationBuilder().token(settings.TOKEN).build()
    main.register_handlers(app)
    conv = app.handlers[0][0]
    assert isinstance(conv, ConversationHandler)
    assert GIF_PACK_NAME_STATE in conv.states

    group1 = app.handlers[1]

    def unwrap(handler):
        return getattr(handler.callback, "_harzad_guarded", handler.callback)

    commands = {h.commands for h in group1 if isinstance(h, CommandHandler)}
    assert frozenset({"gifs"}) in commands
    assert frozenset({"cancel"}) in commands
    link = next(
        h for h in group1
        if isinstance(h, MessageHandler)
        and isinstance(h.filters, dispatch.MediaUrlFilter))
    assert unwrap(link) is tw_download.on_gif_link_handoff
    fallback = next(
        h for h in group1
        if isinstance(h, MessageHandler)
        and unwrap(h) is tw_download.on_gif_name_fallback)
    # the pack-name fallback must sit after the dispatcher
    assert group1.index(link) < group1.index(fallback)


def test_task_label_and_retry_player():
    from utils.tasks import TASK_LABELS
    from bot.handlers.tasks import _retry_players

    assert TASK_LABELS["twitter_gif"] == "Downloading"
    assert _retry_players().get("twitter_gif") is not None


def test_migration_revision_chain():
    from migrations.versions import c4a1e8f2b9d7_twitter_gif_packs as migration

    assert migration.revision == "c4a1e8f2b9d7"
    assert migration.down_revision == "b3e5f7a9c1d2"


# ---------------------------------------------------------------------------
# U5 — the GIF copy deck is pinned, key by key
# ---------------------------------------------------------------------------

# Every user-facing GIF string cycle 003 added. Values are exact: a wording
# change has to update the deck and this table together. The exhaustive
# check below means a NEW GIF_* / TOAST_GIF_* / BTN_GIF* key cannot ship
# unpinned.
GIF_COPY = {
    # download flow (U1)
    "GIF_ACCEPTED": "📥 Got it — checking this X GIF…",
    "GIF_RESOLVING": "🔎 Getting the GIF…\n⏱ {elapsed}s elapsed.",
    "GIF_SLOW": (
        "X is taking longer than usual to answer. I'm still trying.\n"
        "⏱ {elapsed}s elapsed."
    ),
    "GIF_STILL_WORKING": "⬇️ Still working on this GIF.\n⏱ {elapsed}s elapsed.",
    "GIF_CAPTION": "🎞 GIF from @{author}",
    "GIF_INVALID": "That doesn't look like an X post link.",
    "GIF_NOT_A_GIF": (
        "That tweet doesn't have a silent GIF. Nothing was saved."
    ),
    "GIF_FAILED": "I couldn't download this GIF. Try again in a moment.",
    "GIF_CANCELLED": "⏹️ Cancelled.",
    "GIF_SENT_COUNT": "✅ Sent {count} GIF(s).",
    "GIF_PARTIAL": "⚠️ Sent {sent} of {total} GIF(s).",
    # R14 edge media (U4)
    "GIF_MEDIA_TOO_LARGE": (
        "This tweet's GIF is too large for Telegram. Nothing was saved."
    ),
    "GIF_MEDIA_UNREADABLE": (
        "I couldn't read this media. Nothing was saved."
    ),
    "GIF_MEDIA_FLOOD": (
        "⏳ Telegram asked me to wait {seconds}s — stopped after {sent} of "
        "{total} GIF(s)."
    ),
    # naming (U1/U3)
    "GIF_PACK_PROMPT": "Send a name for the new pack (1–40 characters).",
    "GIF_PACK_PROMPT_HINT": (
        "The name is private to you. /cancel stops without saving."
    ),
    "GIF_PACK_SAVED": "✅ Saved to <b>{name}</b>.",
    "GIF_PACK_NAME_EMPTY": "Send a pack name (1–40 characters).",
    "GIF_PACK_NAME_LONG": "That name is too long — 40 characters at most.",
    "GIF_PACK_NAME_CONTROL": (
        "That name has unsupported characters. Try another."
    ),
    "GIF_PACK_NAME_TAKEN": "You already have a pack named {name}.",
    "GIF_PACK_NAME_EXPIRED": (
        "This naming prompt expired. Tap + New pack again."
    ),
    "GIF_PACK_CANCELLED": "Naming cancelled.",
    # menu / picker / pack cards (U1–U3)
    "GIF_MENU_TITLE": "🎞 <b>Your GIF packs</b>",
    "GIF_MENU_PAGE": "Page {page} of {pages}",
    "GIF_MENU_EMPTY": (
        "You haven't saved any GIFs yet. Paste an X GIF link to start."
    ),
    "GIF_UNSORTED": "Unsorted",
    "GIF_PICK_TITLE": "🎞 <b>Save this GIF to a pack</b>",
    "GIF_PICK_PAGE": "Page {page} of {pages}",
    "GIF_PICK_EMPTY": "You have no packs yet. Create one with + New pack.",
    "GIF_PACK_LINE": "{name} · {count}",
    "GIF_PACK_EMPTY": "This pack has no GIFs yet.",
    "GIF_NO_OLDER": "No older GIFs in this pack.",
    "GIF_PACK_DETAIL": "🎞 <b>{name}</b>\n{count} GIF(s).",
    "GIF_BATCH_SENT": "✅ Sent {count} GIF(s).",
    "GIF_BATCH_PARTIAL": "⚠️ Sent {sent} of {total} GIF(s).",
    "GIF_BATCH_FLOOD": (
        "⏳ Telegram asked me to wait {seconds}s — stopped after {sent} of "
        "{total} GIF(s)."
    ),
    "GIF_BATCH_FLOOD_PARTIAL": (
        "⏳ Telegram asked me to wait {seconds}s — stopped after {sent} of "
        "{total} GIF(s); {failed} failed."
    ),
    "GIF_PRIVATE_ONLY": "GIF packs are available in private chat only.",
    # rename / delete (U3)
    "GIF_RENAME_PROMPT": (
        "Send a new name for <b>{name}</b> (1–40 characters)."
    ),
    "GIF_PACK_RENAMED": "✅ Renamed to <b>{name}</b>.",
    "GIF_DELETE_CONFIRM": "Delete <b>{name}</b> and its {gifs}?",
    "GIF_DELETE_COUNT_ONE": "1 GIF",
    "GIF_DELETE_COUNT_MANY": "{count} GIFs",
    # button labels
    "BTN_GIFS": "🎞 GIF packs",
    "BTN_GIF_NEW_PACK": "+ New pack",
    "BTN_GIF_ALL": "📚 My GIFs",
    "BTN_GIF_CANCEL": "✖ Cancel",
    "BTN_GIF_SEND": "📤 Send",
    "BTN_GIF_SEND_NEXT": "📤 Send next 10",
    "BTN_GIF_BACK_PACKS": "← Packs",
    "BTN_GIF_PACK_CHECKED": "✓ {name}",
    "BTN_GIF_MORE": "More →",
    "BTN_GIF_RENAME": "✏️ Rename",
    "BTN_GIF_DELETE": "🗑 Delete",
    "BTN_GIF_DELETE_CONFIRM": "🗑 Yes, delete",
    "BTN_GIF_DELETE_KEEP": "Cancel",
    "BTN_GIF_REMOVE": "🗑 Remove",
    # toasts
    "TOAST_GIF_STALE": "This button expired. Try again.",
    "TOAST_GIF_PRIVATE": "GIF packs are private-chat only.",
    "TOAST_GIF_NO_MORE": "No more GIFs in this pack.",
    "TOAST_GIF_NOT_FOUND": "This GIF is no longer saved.",
    "TOAST_GIF_PACK_NOT_FOUND": "This pack no longer exists.",
    "TOAST_GIF_SAVED": "Saved to {name}.",
    "TOAST_GIF_ALREADY": "Already in {name}.",
    "TOAST_GIF_REMOVED": "Removed from your GIFs.",
    "TOAST_GIF_PACK_DELETED": "Pack deleted.",
    "TOAST_GIF_BUSY": "Still sending your GIFs — one moment.",
}


# Every parameterized key as the user actually sees it. Literal output, not
# `copy.X.format(...)`: a template shuffle that still equals itself fails.
RENDERED_GIF_COPY = [
    ("GIF_RESOLVING", {"elapsed": 7},
     "🔎 Getting the GIF…\n⏱ 7s elapsed."),
    ("GIF_SLOW", {"elapsed": 12},
     "X is taking longer than usual to answer. I'm still trying.\n"
     "⏱ 12s elapsed."),
    ("GIF_STILL_WORKING", {"elapsed": 30},
     "⬇️ Still working on this GIF.\n⏱ 30s elapsed."),
    ("GIF_CAPTION", {"author": "shinya_dono"}, "🎞 GIF from @shinya_dono"),
    ("GIF_SENT_COUNT", {"count": 2}, "✅ Sent 2 GIF(s)."),
    ("GIF_PARTIAL", {"sent": 1, "total": 2}, "⚠️ Sent 1 of 2 GIF(s)."),
    ("GIF_MEDIA_FLOOD", {"seconds": 5, "sent": 0, "total": 2},
     "⏳ Telegram asked me to wait 5s — stopped after 0 of 2 GIF(s)."),
    ("GIF_PACK_SAVED", {"name": "A"}, "✅ Saved to <b>A</b>."),
    ("GIF_PACK_NAME_TAKEN", {"name": "Cats"},
     "You already have a pack named Cats."),
    ("GIF_MENU_PAGE", {"page": 2, "pages": 3}, "Page 2 of 3"),
    ("GIF_PICK_PAGE", {"page": 2, "pages": 2}, "Page 2 of 2"),
    ("GIF_PACK_LINE", {"name": "A", "count": 3}, "A · 3"),
    ("GIF_PACK_DETAIL", {"name": "A", "count": 2},
     "🎞 <b>A</b>\n2 GIF(s)."),
    ("GIF_BATCH_SENT", {"count": 10}, "✅ Sent 10 GIF(s)."),
    ("GIF_BATCH_PARTIAL", {"sent": 1, "total": 2},
     "⚠️ Sent 1 of 2 GIF(s)."),
    ("GIF_BATCH_FLOOD", {"seconds": 17, "sent": 3, "total": 10},
     "⏳ Telegram asked me to wait 17s — stopped after 3 of 10 GIF(s)."),
    ("GIF_BATCH_FLOOD_PARTIAL",
     {"seconds": 9, "sent": 1, "total": 3, "failed": 1},
     "⏳ Telegram asked me to wait 9s — stopped after 1 of 3 GIF(s); "
     "1 failed."),
    ("GIF_RENAME_PROMPT", {"name": "A"},
     "Send a new name for <b>A</b> (1–40 characters)."),
    ("GIF_PACK_RENAMED", {"name": "B"}, "✅ Renamed to <b>B</b>."),
    ("GIF_DELETE_CONFIRM", {"name": "A", "gifs": "2 GIFs"},
     "Delete <b>A</b> and its 2 GIFs?"),
    ("GIF_DELETE_COUNT_ONE", {}, "1 GIF"),
    ("GIF_DELETE_COUNT_MANY", {"count": 2}, "2 GIFs"),
    ("BTN_GIF_PACK_CHECKED", {"name": "A"}, "✓ A"),
    ("TOAST_GIF_SAVED", {"name": "A"}, "Saved to A."),
    ("TOAST_GIF_ALREADY", {"name": "B"}, "Already in B."),
]


def test_every_gif_copy_key_is_pinned():
    for name, expected in GIF_COPY.items():
        assert getattr(copy, name) == expected, name
    shipped = {name for name in dir(copy)
               if name.startswith(("GIF_", "TOAST_GIF_", "BTN_GIF"))}
    assert shipped == set(GIF_COPY), f"unpinned GIF copy: {shipped - set(GIF_COPY)}"


@pytest.mark.parametrize("key,args,expected", RENDERED_GIF_COPY)
def test_gif_copy_renders_the_pinned_text(key, args, expected):
    assert getattr(copy, key).format(**args) == expected


def test_gif_toasts_fit_telegram():
    for name in dir(copy):
        if name.startswith("TOAST_GIF_"):
            text = getattr(copy, name).format(name="A")
            assert len(text) <= 64, name


# --- live canary (excluded by the default `-m 'not live'`) -------------------

@pytest.mark.live
async def test_live_syndication_canary():
    client = TwitterClient(
        base=settings.TWITTER_API_BASE,
        proxy=settings.TWITTER_PROXY or None)
    try:
        media = await client.fetch_media(GIF_TWEET)
    finally:
        await client.close()
    assert media and media[0].mp4_url.startswith("https://video.twimg.com/")

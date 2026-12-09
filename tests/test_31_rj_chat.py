"""#31 RadioJavan chat skeleton (cycle 002 U1).

Drives the real handlers with a fake bot and the RJ client pointed at the
001 fake upstream (`tests.test_30_radiojavan.make_rj_app`): the menu, the
three feeds with local paging, More (next upstream page), Play (audio only,
no library row), and the trust boundary (private/owner/stale/bad-page
toasts, escaped catalog strings, keyboard budgets).

`▶ n` runs as a registered background task; every delivery is observed by
awaiting `task.worker` (R12).
"""
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import TestServer

import web.rj_save as rj_save
from bot.handlers import radiojavan
from connectors.db import SessionLocal
from models.track import Track
from tests.test_30_radiojavan import make_rj_app
from utils import copy, keyboards
from utils.tasks import get_registry
from utils.tokens import get_token_store
from web.rj_client import RjClient


def _fresh_tg_id() -> int:
    return 2_000_000_000 + int(uuid.uuid4().int % 100_000_000)


@pytest.fixture
def rj_user():
    tg_id = _fresh_tg_id()
    yield tg_id
    db = SessionLocal()
    try:
        db.query(Track).filter(Track.tg_id == tg_id).delete(
            synchronize_session=False)
        db.commit()
    finally:
        db.close()


@pytest.fixture
async def rj_upstream(tmp_path, monkeypatch):
    """The 001 fake upstream + a real client (+ a tmp staging folder)."""
    media_hits: dict = {}
    song_hits: dict = {}
    upstream = TestServer(make_rj_app(media_hits, song_hits))
    await upstream.start_server()
    origin = str(upstream.make_url("/")).rstrip("/")
    monkeypatch.setattr(rj_save, "DOWNLOAD_MP3_PATH",
                        str(tmp_path / "staging"))
    client = RjClient(base=origin + "/api2", media_hosts=("127.0.0.1",))
    yield SimpleNamespace(client=client, origin=origin, staging=tmp_path
                          / "staging")
    await client.close()
    await upstream.close()


def _item(n: int, *, sid: str | None = None, title: str | None = None,
          artist: str | None = None) -> dict:
    return {
        "id": sid or str(100_000 + n),
        "title": title if title is not None else f"Song {n}",
        "artist": artist if artist is not None else f"Artist {n}",
        "album": None,
        "duration_sec": 200.0,
        "cover_url": None,
        "permalink": None,
        "share_url": None,
    }


class _FeedApi:
    """Browse comes from the test's item list; everything else (song,
    media_url, session, …) is the real client pointed at the fake."""

    def __init__(self, real, items, *, pages: dict | None = None):
        self._real = real
        self.items = items
        self.pages = pages or {}
        self.browse_calls: list[tuple[str, int]] = []

    async def browse(self, feed: str, page: int) -> dict:
        self.browse_calls.append((feed, page))
        items = self.pages.get(page, self.items)
        return {"feed": feed, "page": page, "items": items}

    def __getattr__(self, name):
        return getattr(self._real, name)


def make_context(api, bot):
    return SimpleNamespace(
        bot=bot, rj=api,
        application=SimpleNamespace(bot_data={"rj_client": api}),
        user_data={},
    )


def make_bot() -> AsyncMock:
    bot = AsyncMock()
    bot.send_message.return_value = SimpleNamespace(message_id=900)
    return bot


def make_callback(data: str, *, user_id: int, chat_type: str = "private",
                  chat_id: int | None = None):
    message = SimpleNamespace(
        chat_id=chat_id or user_id, message_id=600,
        audio=None, video=None, document=None, animation=None, voice=None,
        video_note=None,
    )
    cq = SimpleNamespace(data=data, message=message)
    cq.answer = AsyncMock()
    return SimpleNamespace(
        callback_query=cq,
        effective_chat=SimpleNamespace(id=chat_id or user_id,
                                       type=chat_type),
        effective_user=SimpleNamespace(id=user_id),
    )


async def _command(context, *, chat_id: int, chat_type: str = "private"):
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id, type=chat_type),
        effective_user=SimpleNamespace(id=chat_id),
    )
    await radiojavan.handler(update, context)
    return update


def _callbacks(markup) -> list[str]:
    return [b.callback_data for row in markup.inline_keyboard for b in row
            if b.callback_data]


def _find(markup, prefix: str) -> str:
    for cb in _callbacks(markup):
        if cb.startswith(prefix):
            return cb
    raise AssertionError(f"no {prefix!r} button in {_callbacks(markup)}")


def _last_edit(bot) -> tuple[str, object]:
    kwargs = bot.edit_message_text.await_args.kwargs
    return kwargs["text"], kwargs["reply_markup"]


def _seed_feed_token(context, tg_id: int, *, kind: str = "feed"):
    return get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": kind, "feed": "trending", "upstream_page": 1,
         "items": [_item(1)], "page": 1, "page_size": 5, "tg_id": tg_id},
        radiojavan.RJ_TTL_SECONDS,
    )


# ---------------------------------------------------------------------------
# R1 — the menu
# ---------------------------------------------------------------------------

async def test_private_menu_renders_feeds_search_and_open(
        monkeypatch, rj_user):
    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL",
                        "https://app.test/")
    api = _FeedApi(None, [])
    bot = make_bot()
    context = make_context(api, bot)

    await _command(context, chat_id=rj_user)

    assert bot.send_message.await_count == 1
    kwargs = bot.send_message.await_args.kwargs
    assert kwargs["chat_id"] == rj_user
    assert kwargs["parse_mode"] == "HTML"
    markup = kwargs["reply_markup"]
    assert len(markup.inline_keyboard) <= 8
    callbacks = _callbacks(markup)
    for cb in ("rj:feed:featured:1", "rj:feed:trending:1",
               "rj:feed:popular:1", "rj:search"):
        assert cb in callbacks
    web = [b for row in markup.inline_keyboard for b in row
           if b.web_app is not None]
    assert len(web) == 1
    assert web[0].text == copy.RJ_OPEN_BUTTON
    assert web[0].web_app.url == "https://app.test/radiojavan"
    assert api.browse_calls == []


async def test_private_menu_drops_only_the_web_app_button(
        monkeypatch, rj_user):
    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL", "")
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)

    await _command(context, chat_id=rj_user)

    markup = bot.send_message.await_args.kwargs["reply_markup"]
    callbacks = _callbacks(markup)
    assert "rj:feed:featured:1" in callbacks and "rj:search" in callbacks
    assert all(b.web_app is None
               for row in markup.inline_keyboard for b in row)


async def test_group_command_is_one_line_without_a_keyboard(rj_user):
    bot = make_bot()
    api = _FeedApi(None, [])
    context = make_context(api, bot)

    await _command(context, chat_id=rj_user, chat_type="group")

    assert bot.send_message.await_count == 1
    kwargs = bot.send_message.await_args.kwargs
    assert kwargs["reply_markup"] is None
    assert "\n" not in kwargs["text"]
    assert api.browse_calls == []


# ---------------------------------------------------------------------------
# R2 / R3 — feed pages, More, Play
# ---------------------------------------------------------------------------

def _twelve_items() -> list[dict]:
    items = [_item(i) for i in range(1, 13)]
    # the fake upstream only knows 160886; make it row 6 so Play on page 2
    # resolves a real detail/media pair.
    items[5] = _item(6, sid="160886", title="Zakaria", artist="Sasy")
    return items


async def test_feed_page_two_shows_rows_six_to_ten_and_play_sends_row_six(
        rj_upstream, rj_user):
    api = _FeedApi(rj_upstream.client, _twelve_items())
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "Song 1" in text and "Song 5" in text and "Song 6" not in text
    assert "http" not in text
    assert len(markup.inline_keyboard) <= 8
    page_cb = _find(markup, "rj:page:")
    assert api.browse_calls == [("trending", 1)]  # no fetch for page 1

    await radiojavan.on_rj_page(
        make_callback(page_cb, user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "6. Zakaria — Sasy" in text
    assert "Song 7" in text and "Song 10" in text and "Song 11" not in text
    # local paging reads the frozen page — never the upstream (R2)
    assert api.browse_calls == [("trending", 1)]

    # Play row 1 of page 2 = row 6 overall, and the handler has not waited.
    row_cb = _find(markup, "rj:row:")
    row_token = row_cb.split(":")[2]
    await radiojavan.on_rj_row(
        make_callback(row_cb, user_id=rj_user), context)

    registry = get_registry(context)
    tasks = registry.active_for(rj_user)
    assert len(tasks) == 1
    task = tasks[0]
    assert task.kind == "radiojavan"
    assert task.title == "Zakaria"
    assert bot.send_audio.await_count == 0  # the handler returned first
    assert not task.worker.done()

    await task.worker

    assert task.status == "done"
    assert task.note == "sent"
    assert bot.send_audio.await_count == 1
    kwargs = bot.send_audio.await_args.kwargs
    assert kwargs["chat_id"] == rj_user
    assert kwargs["title"] == "Zakaria"
    assert kwargs["performer"] == "Sasy"
    assert kwargs["reply_markup"] is not None
    # the delivered audio keeps the list working: the list keyboard, and
    # the row button names the same snapshot (not some other card's token)
    carried = _callbacks(kwargs["reply_markup"])
    assert row_cb in carried
    assert any(cb.startswith(f"rj:row:{row_token}:") for cb in carried)

    # R3: no library row and no staging file survives
    assert list(rj_upstream.staging.glob("rj-*")) == []
    db = SessionLocal()
    try:
        assert db.query(Track).filter(
            Track.tg_id == rj_user,
            Track.track_key.like("rj:%"),
        ).count() == 0
    finally:
        db.close()


async def test_more_fetches_upstream_page_two_and_an_empty_page_is_honest(
        rj_upstream, rj_user):
    items = [_item(i) for i in range(1, 7)]  # 2 local pages
    api = _FeedApi(rj_upstream.client, items, pages={2: []})
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, markup = _last_edit(bot)
    page_cb = _find(markup, "rj:page:")

    await radiojavan.on_rj_page(
        make_callback(page_cb, user_id=rj_user), context)
    _, markup = _last_edit(bot)
    more_cb = _find(markup, "rj:more:")

    await radiojavan.on_rj_more(
        make_callback(more_cb, user_id=rj_user), context)

    assert ("trending", 2) in api.browse_calls
    text, markup = _last_edit(bot)
    assert "No more songs" in text
    assert "rj:feed:trending:1" in _callbacks(markup)
    assert "rj:menu" in _callbacks(markup)


# ---------------------------------------------------------------------------
# R7 / R11 — the trust boundary and keyboard budgets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("page", ["0", "99999"])
async def test_bad_feed_pages_toast_without_an_upstream_call(page, rj_user):
    api = _FeedApi(None, [])
    bot = make_bot()
    context = make_context(api, bot)
    update = make_callback(f"rj:feed:trending:{page}", user_id=rj_user)

    await radiojavan.on_rj_feed(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_BAD_PAGE)
    assert api.browse_calls == []
    assert bot.edit_message_text.await_count == 0
    assert bot.send_audio.await_count == 0


async def test_stale_token_toasts_and_render_nothing(rj_user):
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    update = make_callback(f"rj:row:{'deadbeef'}:1", user_id=rj_user)

    await radiojavan.on_rj_row(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 0
    assert bot.send_audio.await_count == 0


async def test_another_users_token_is_inert(rj_user):
    other = _fresh_tg_id()
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = _seed_feed_token(context, other)
    update = make_callback(f"rj:row:{token}:1", user_id=rj_user)

    await radiojavan.on_rj_row(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_group_tap_on_a_card_toasts_with_zero_sends(rj_user):
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = _seed_feed_token(context, rj_user)
    update = make_callback(f"rj:row:{token}:1", user_id=rj_user,
                           chat_type="group")

    await radiojavan.on_rj_row(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_PRIVATE)
    assert bot.send_audio.await_count == 0
    assert bot.edit_message_text.await_count == 0


async def test_a_second_play_tap_is_busy_and_creates_no_task(
        rj_upstream, rj_user):
    """R12: the handler sets the per-user busy key and the worker's
    `finally` clears it — a tap while one delivery runs is refused."""
    api = _FeedApi(rj_upstream.client,
                   [_item(1, sid="160886", title="Zakaria",
                          artist="Sasy")])
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, markup = _last_edit(bot)
    row_cb = _find(markup, "rj:row:")

    await radiojavan.on_rj_row(
        make_callback(row_cb, user_id=rj_user), context)
    registry = get_registry(context)
    first = registry.active_for(rj_user)
    assert len(first) == 1
    assert rj_user in context.application.bot_data[radiojavan.RJ_BUSY_KEY]

    second = make_callback(row_cb, user_id=rj_user)
    await radiojavan.on_rj_row(second, context)

    second.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_BUSY)
    assert registry.active_for(rj_user) == first
    assert bot.send_audio.await_count == 0

    await first[0].worker
    assert first[0].status == "done"
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()


async def test_feed_edits_a_deleted_message_into_a_fresh_card(rj_user):
    """R11: when the clicked message is a delivered audio (or was
    deleted), the card is re-sent, never edited over the file."""
    bot = make_bot()
    context = make_context(_FeedApi(None, [_item(1)]), bot)
    update = make_callback("rj:feed:trending:1", user_id=rj_user)
    update.callback_query.message.audio = SimpleNamespace(file_id="f1")

    await radiojavan.on_rj_feed(update, context)

    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 1
    assert "Song 1" in bot.send_message.await_args.kwargs["text"]


def test_the_bot_application_installs_mycontext():
    """`context.rj` (Play, Get again) only exists when the builder
    installs MyContext — keep the wiring live."""
    import re
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "main.py").read_text(
        encoding="utf-8")
    assert re.search(r"^\s*\.context_types\(context_types\)", source,
                     re.MULTILINE), "main.py no longer installs MyContext"


async def test_hostile_catalog_strings_render_escaped(rj_user):
    items = [_item(1, title="A <b> & B", artist="X & Y")]
    bot = make_bot()
    context = make_context(_FeedApi(None, items), bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)

    text, _ = _last_edit(bot)
    assert "A &lt;b&gt; &amp; B" in text
    assert "X &amp; Y" in text
    assert "A <b> & B" not in text
    assert "http" not in text


async def test_a_task_title_is_escaped_for_the_tasks_view(rj_upstream,
                                                          rj_user):
    """The same upstream title reaches /tasks' HTML row: escape at
    storage, never interpolate raw (§4.2)."""
    items = [_item(1, title="A <b> & B", artist="X")]
    bot = make_bot()
    context = make_context(_FeedApi(rj_upstream.client, items), bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, markup = _last_edit(bot)

    await radiojavan.on_rj_row(
        make_callback(_find(markup, "rj:row:"), user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]

    assert task.title == "A &lt;b&gt; &amp; B"
    assert "A &lt;b&gt; &amp; B" in task.row()
    await task.worker


async def test_a_row_index_past_the_rendered_page_is_stale(rj_user):
    """R2: i is the rendered page's position — a crafted index 6 on a
    5-row card must not play a hidden item."""
    bot = make_bot()
    context = make_context(_FeedApi(None, [_item(1)]), bot)
    token = _seed_feed_token(context, rj_user)
    update = make_callback(f"rj:row:{token}:6", user_id=rj_user)

    await radiojavan.on_rj_row(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert get_registry(context).active_for(rj_user) == []
    assert bot.send_audio.await_count == 0


def test_keyboards_stay_within_row_and_payload_budgets():
    markups = [
        keyboards.rj_menu_keyboard("https://app.test/radiojavan"),
        keyboards.rj_feed_keyboard(
            "abcd1234", page=1, pages=3, count=5, more_available=False),
        keyboards.rj_feed_keyboard(
            "abcd1234", page=3, pages=3, count=5, more_available=True),
        keyboards.rj_no_more_keyboard("trending"),
        keyboards.rj_error_keyboard("trending", 1),
    ]
    for markup in markups:
        assert len(markup.inline_keyboard) <= 8
        for cb in _callbacks(markup):
            assert len(cb.encode("utf-8")) <= 64

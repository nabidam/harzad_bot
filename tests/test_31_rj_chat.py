"""#31 RadioJavan chat (cycle 002 U1–U4, pinned by U7).

Drives the real handlers with a fake bot and the RJ client pointed at the
001 fake upstream (`tests.test_30_radiojavan.make_rj_app`): the menu, the
three feeds with local paging, More (next upstream page), Play (audio only,
no library row), the song card (Play / Save / Artist / Back), the typed
search prompt and its grouped results, and the trust boundary
(private/owner/stale/bad-page toasts, escaped catalog strings, keyboard
budgets).

`▶ n` / Play / Save run as registered background tasks; every delivery is
observed by awaiting `task.worker` (R12). The chat copy deck is pinned
key-by-key in the table at the end, so a wording change and a new RJ_* key
both have to face a test.
"""
import re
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
from utils.constants import keyboards as rj_patterns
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


def _seed_detail_token(context, tg_id: int, item: dict, *, back=None,
                       feed=None):
    return get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "detail", "item": item, "tg_id": tg_id,
         "back": back, "feed": feed},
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
    # the task exists and has not finished: that is why the gate refuses
    assert not first[0].worker.done()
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


# ---------------------------------------------------------------------------
# R4 / R7 / R11 — the song card (U2)
# ---------------------------------------------------------------------------

async def test_detail_card_has_play_save_artist_open_and_back(
        monkeypatch, rj_user):
    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL",
                        "https://app.test/")
    items = [_item(1, sid="160886", title="A <b> & B", artist="X & Y")]
    api = _FeedApi(None, items)
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, feed_markup = _last_edit(bot)
    detail_cb = _find(feed_markup, "rj:d:")
    assert detail_cb.startswith(
        f"rj:d:{_find(feed_markup, 'rj:row:').split(':')[2]}:1")

    await radiojavan.on_rj_detail_open(
        make_callback(detail_cb, user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "A &lt;b&gt; &amp; B" in text and "A <b> & B" not in text
    assert "X &amp; Y" in text
    assert copy.RJ_DETAIL_SOURCE in text
    assert "http" not in text  # no media URL or path in the card
    callbacks = _callbacks(markup)
    token = _find(markup, "rj:play:").split(":")[2]
    for cb in (f"rj:play:{token}", f"rj:save:{token}",
               f"rj:back:{token}"):
        assert cb in callbacks
    assert any(cb.startswith("rj:ar:") for cb in callbacks)
    web = [b for row in markup.inline_keyboard for b in row
           if b.web_app is not None]
    assert len(web) == 1
    assert web[0].web_app.url == "https://app.test/radiojavan"
    assert len(markup.inline_keyboard) <= 8
    assert api.browse_calls == [("trending", 1)]  # no song fetch on open


async def test_detail_card_drops_open_without_a_mini_app(monkeypatch, rj_user):
    monkeypatch.setattr(radiojavan.settings, "MINIAPP_URL", "")
    api = _FeedApi(None, [_item(1, sid="160886")])
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, feed_markup = _last_edit(bot)
    await radiojavan.on_rj_detail_open(
        make_callback(_find(feed_markup, "rj:d:"), user_id=rj_user), context)

    _, markup = _last_edit(bot)
    assert all(b.web_app is None
               for row in markup.inline_keyboard for b in row)
    assert any(cb.startswith("rj:ar:") for cb in _callbacks(markup))


async def test_save_delivers_the_row_and_flips_the_card_to_saved(
        rj_upstream, rj_user):
    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)

    await radiojavan.on_rj_detail(
        make_callback(f"rj:save:{token}", user_id=rj_user), context)

    # the card flips to the disabled Saving… state before the delivery
    text, markup = _last_edit(bot)
    assert "Saving" in text
    assert f"rj:save:{token}" in _callbacks(markup)
    assert bot.send_audio.await_count == 0  # the handler returned first
    tasks = get_registry(context).active_for(rj_user)
    assert len(tasks) == 1
    task = tasks[0]
    assert task.kind == "radiojavan"
    assert not task.worker.done()
    assert rj_user in context.application.bot_data[radiojavan.RJ_BUSY_KEY]

    await task.worker

    assert task.status == "done"
    assert task.note == "saved"
    assert bot.send_audio.await_count == 1
    kwargs = bot.send_audio.await_args.kwargs
    assert kwargs["chat_id"] == rj_user
    assert kwargs["title"] == "Zakaria"
    carried = _callbacks(kwargs["reply_markup"])
    assert f"rj:play:{token}" in carried
    assert not any(cb.startswith(f"rj:save:{token}") for cb in carried)

    text, markup = _last_edit(bot)
    assert "Saved" in text and "Saving" not in text
    assert not any(cb.startswith(f"rj:save:{token}")
                   for cb in _callbacks(markup))
    # R11: the worker edited the SAME captured card
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 600
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()
    assert list(rj_upstream.staging.glob("rj-*")) == []

    db = SessionLocal()
    try:
        rows = db.query(Track).filter(
            Track.tg_id == rj_user,
            Track.track_key.like("rj:%"),
        ).all()
        assert [row.track_key for row in rows] == ["rj:160886"]
    finally:
        db.close()


async def test_play_delivery_failure_finishes_failed_and_releases_busy(
        rj_upstream, rj_user):
    """R12: a refused upload is an honest failed task, not a wedged busy
    key — the finally always frees this user."""
    from telegram.error import TelegramError

    api = _FeedApi(rj_upstream.client,
                   [_item(1, sid="160886", title="Zakaria")])
    bot = make_bot()
    bot.send_audio.side_effect = TelegramError("boom")
    context = make_context(api, bot)
    token = _seed_feed_token(context, rj_user)

    await radiojavan.on_rj_row(
        make_callback(f"rj:row:{token}:1", user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "failed"
    assert task.note
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()
    assert get_registry(context).active_for(rj_user) == []


async def test_busy_key_is_per_user(rj_upstream, rj_user):
    """R12: one user's running delivery never blocks another user."""
    item = _item(1, sid="160886", title="Zakaria")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    other = 222

    def feed_token(tg_id: int) -> str:
        return get_token_store(context, radiojavan.RJ_STORE).put(
            {"kind": "feed", "feed": "trending", "upstream_page": 1,
             "items": [item], "page": 1, "page_size": 5,
             "tg_id": tg_id},
            radiojavan.RJ_TTL_SECONDS)

    token_a = feed_token(rj_user)
    token_b = feed_token(other)

    await radiojavan.on_rj_row(
        make_callback(f"rj:row:{token_a}:1", user_id=rj_user), context)
    first = get_registry(context).active_for(rj_user)[0]
    assert not first.worker.done()

    update_b = make_callback(f"rj:row:{token_b}:1", user_id=other)
    await radiojavan.on_rj_row(update_b, context)
    update_b.callback_query.answer.assert_awaited_once_with()

    second = get_registry(context).active_for(other)
    assert len(second) == 1
    await second[0].worker
    await first.worker
    assert first.status == "done" and first.note == "sent"
    assert second[0].status == "done" and second[0].note == "sent"
    assert bot.send_audio.await_count == 2
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()


def test_rj_snapshots_live_for_five_minutes():
    """§4.3: every RJ card/token is a 300 s snapshot (walkthrough step 6)."""
    assert radiojavan.RJ_TTL_SECONDS == 300


async def test_save_failure_shows_an_inline_error_and_no_row(
        rj_upstream, rj_user):
    item = _item(1, sid="999999")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)

    await radiojavan.on_rj_detail(
        make_callback(f"rj:save:{token}", user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "failed"
    assert bot.send_audio.await_count == 0
    text, markup = _last_edit(bot)
    assert "doesn't exist" in text  # the honest 404 sentence
    assert "Saving" not in text
    assert f"rj:save:{token}" in _callbacks(markup)  # Save is usable again
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()
    db = SessionLocal()
    try:
        assert db.query(Track).filter(
            Track.tg_id == rj_user,
            Track.track_key.like("rj:%"),
        ).count() == 0
    finally:
        db.close()


async def test_save_from_a_delivered_audio_uses_a_fresh_card(
        rj_upstream, rj_user):
    """R4/R11: a card tapped on a delivered audio is re-sent, never
    edited over the file; the worker edits the fresh card."""
    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)
    update = make_callback(f"rj:save:{token}", user_id=rj_user)
    update.callback_query.message.audio = SimpleNamespace(file_id="f1")

    await radiojavan.on_rj_detail(update, context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "done"
    edited_ids = [c.kwargs["message_id"]
                  for c in bot.edit_message_text.await_args_list]
    assert 600 not in edited_ids            # the audio was never touched
    assert edited_ids and edited_ids[-1] == 900  # the fresh card
    assert bot.send_message.await_count == 1
    assert "Saved" in bot.edit_message_text.await_args.kwargs["text"]


async def test_a_failed_saving_render_releases_the_busy_key(rj_user):
    """R12: the claim is released when the handler starts nothing —
    otherwise the user is locked out of Play/Save until restart."""
    from telegram.error import TelegramError

    bot = make_bot()
    bot.send_message.side_effect = TelegramError("chat not found")
    context = make_context(_FeedApi(None, [_item(1, sid="160886")]), bot)
    token = _seed_detail_token(context, rj_user, _item(1, sid="160886"))
    update = make_callback(f"rj:save:{token}", user_id=rj_user)
    update.callback_query.message.audio = SimpleNamespace(file_id="f1")

    with pytest.raises(TelegramError):
        await radiojavan.on_rj_detail(update, context)

    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()
    assert get_registry(context).active_for(rj_user) == []


async def test_a_saved_delivery_stays_done_when_the_card_edit_fails(
        rj_upstream, rj_user):
    """A delivered save must not be reported failed (nor finished
    twice) just because the post-delivery card render failed."""
    from telegram.error import TelegramError

    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)

    await radiojavan.on_rj_detail(
        make_callback(f"rj:save:{token}", user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]

    bot.edit_message_text.side_effect = TelegramError("gone")
    bot.send_message.side_effect = TelegramError("gone")
    await task.worker

    assert task.status == "done" and task.note == "saved"
    recent = get_registry(context).recent_for(rj_user, limit=10)
    assert [t.token for t in recent] == [task.token]
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()


async def test_play_or_save_on_an_entity_token_is_refused(rj_user):
    """A crafted play/save on an artist (or playlist) token never
    delivers: only a detail snapshot belongs to those actions."""
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "artist", "name": "Sasy", "title": "Sasy",
         "tg_id": rj_user, "back": None},
        radiojavan.RJ_TTL_SECONDS)

    update = make_callback(f"rj:save:{token}", user_id=rj_user)
    await radiojavan.on_rj_detail(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert get_registry(context).active_for(rj_user) == []
    assert bot.send_audio.await_count == 0


async def test_play_from_the_detail_card_sends_audio_and_no_row(        rj_upstream, rj_user):
    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)

    await radiojavan.on_rj_detail(
        make_callback(f"rj:play:{token}", user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "done" and task.note == "sent"
    assert bot.send_audio.await_count == 1
    carried = _callbacks(bot.send_audio.await_args.kwargs["reply_markup"])
    assert f"rj:play:{token}" in carried
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()
    db = SessionLocal()
    try:
        assert db.query(Track).filter(
            Track.tg_id == rj_user,
            Track.track_key.like("rj:%"),
        ).count() == 0
    finally:
        db.close()


async def test_detail_back_returns_to_the_feed_page_it_was_opened_from(
        rj_user):
    items = _twelve_items()
    api = _FeedApi(None, items)
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, markup = _last_edit(bot)
    await radiojavan.on_rj_page(
        make_callback(_find(markup, "rj:page:"), user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert "6. Zakaria — Sasy" in text and "Song 11" not in text

    detail_cb = _find(markup, "rj:d:")
    await radiojavan.on_rj_detail_open(
        make_callback(detail_cb, user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert "Zakaria" in text and "Sasy" in text

    await radiojavan.on_rj_detail(
        make_callback(_find(markup, "rj:back:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_FEED_HEAD.format(title="Trending", page=2,
                                    pages=3) in text
    assert "6. Zakaria — Sasy" in text
    assert "Song 10" in text and "Song 11" not in text
    assert api.browse_calls == [("trending", 1)]  # Back never refetches


async def test_expired_detail_origin_falls_back_to_the_feed_page_one(
        rj_user):
    item = _item(1, sid="160886")
    api = _FeedApi(None, [_item(2), item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item, feed="trending",
                               back={"token": "deadbeef", "page": 3})

    await radiojavan.on_rj_detail(
        make_callback(f"rj:back:{token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_FEED_HEAD.format(title="Trending", page=1,
                                    pages=1) in text
    assert any(cb.startswith("rj:row:") for cb in _callbacks(markup))
    assert api.browse_calls == [("trending", 1)]


async def test_expired_artist_origin_falls_back_to_the_menu(rj_user):
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = _seed_detail_token(context, rj_user, _item(1),
                               back={"token": "deadbeef", "page": 1})

    await radiojavan.on_rj_detail(
        make_callback(f"rj:back:{token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_MENU_BODY in text
    assert any(cb.startswith("rj:feed:") for cb in _callbacks(markup))


async def test_artist_key_opens_the_artist_card_and_back_returns_to_detail(
        rj_upstream, rj_user):
    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_feed(
        make_callback("rj:feed:trending:1", user_id=rj_user), context)
    _, feed_markup = _last_edit(bot)
    await radiojavan.on_rj_detail_open(
        make_callback(_find(feed_markup, "rj:d:"), user_id=rj_user), context)
    _, detail_markup = _last_edit(bot)
    artist_cb = _find(detail_markup, "rj:ar:")

    await radiojavan.on_rj_artist(
        make_callback(artist_cb, user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "Sasy" in text
    assert "290,126 followers" in text  # the fixture's follower line
    assert "1. Zakaria — Sasy" in text
    assert "http" not in text
    assert len(markup.inline_keyboard) <= 8
    callbacks = _callbacks(markup)
    assert any(cb.startswith("rj:row:") for cb in callbacks)
    assert any(cb.startswith("rj:d:") for cb in callbacks)
    assert api.browse_calls == [("trending", 1)]  # artist comes from /artist

    # the shared list pager works on the entity snapshot (6 songs, 2 pages)
    await radiojavan.on_rj_page(
        make_callback(_find(markup, "rj:page:"), user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert "6. Baradarane Leila — Sasy" in text
    assert "1. Zakaria" not in text

    await radiojavan.on_rj_detail(
        make_callback(_find(markup, "rj:back:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_DETAIL_SOURCE in text and "Zakaria" in text
    assert any(cb.startswith("rj:play:") for cb in _callbacks(markup))


async def test_playlist_entry_opens_the_playlist_card_with_back(
        rj_upstream, rj_user):
    """`rj:pl:<token>` is a real entry (U3 mints search tokens): the
    card renders its hero, ordered songs and the snapshot's Back."""
    bot = make_bot()
    context = make_context(_FeedApi(rj_upstream.client, []), bot)
    detail_token = _seed_detail_token(context, rj_user, _item(1))
    token = get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "playlist", "playlist_id": "fa1b2a5c347f",
         "title": "Best of Sasy", "owner": None, "count": None, "items": [],
         "page": 1, "page_size": 5, "tg_id": rj_user,
         "back": {"token": detail_token, "page": 1}},
        radiojavan.RJ_TTL_SECONDS,
    )

    await radiojavan.on_rj_playlist(
        make_callback(f"rj:pl:{token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "Best of Sasy" in text
    assert "By Radio Javan · 32 songs" in text
    assert "1. Zakaria — Sasy" in text
    assert "http" not in text
    assert len(markup.inline_keyboard) <= 8

    await radiojavan.on_rj_detail(
        make_callback(_find(markup, "rj:back:"), user_id=rj_user), context)
    text, _ = _last_edit(bot)
    assert copy.RJ_DETAIL_SOURCE in text


async def test_stale_detail_token_toasts_and_runs_nothing(rj_user):
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    update = make_callback("rj:play:deadbeef", user_id=rj_user)

    await radiojavan.on_rj_detail(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 0
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_a_foreign_detail_token_cannot_save(rj_user):
    other = _fresh_tg_id()
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = _seed_detail_token(context, other, _item(1, sid="160886"))
    update = make_callback(f"rj:save:{token}", user_id=rj_user)

    await radiojavan.on_rj_detail(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert bot.edit_message_text.await_count == 0
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []
    assert rj_user not in context.application.bot_data.get(
        radiojavan.RJ_BUSY_KEY, set())


async def test_group_detail_tap_toasts_and_sends_nothing(rj_user):
    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    token = _seed_detail_token(context, rj_user, _item(1))
    update = make_callback(f"rj:save:{token}", user_id=rj_user,
                           chat_type="group")

    await radiojavan.on_rj_detail(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_PRIVATE)
    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 0
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_a_second_save_tap_is_busy_and_creates_no_task(
        rj_upstream, rj_user):
    item = _item(1, sid="160886", title="Zakaria", artist="Sasy")
    api = _FeedApi(rj_upstream.client, [item])
    bot = make_bot()
    context = make_context(api, bot)
    token = _seed_detail_token(context, rj_user, item)
    save_cb = f"rj:save:{token}"

    await radiojavan.on_rj_detail(
        make_callback(save_cb, user_id=rj_user), context)
    registry = get_registry(context)
    first = registry.active_for(rj_user)
    assert len(first) == 1
    # the save job is genuinely still running (busy gate, R12)
    assert not first[0].worker.done()
    assert bot.edit_message_text.await_count == 1

    second = make_callback(save_cb, user_id=rj_user)
    await radiojavan.on_rj_detail(second, context)

    second.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_BUSY)
    assert registry.active_for(rj_user) == first
    assert bot.edit_message_text.await_count == 1  # no second render
    assert bot.send_audio.await_count == 0

    await first[0].worker
    assert first[0].status == "done"
    assert context.application.bot_data[radiojavan.RJ_BUSY_KEY] == set()


# ---------------------------------------------------------------------------
# R5 / R7 / R11 — typed search (U3)
# ---------------------------------------------------------------------------

def make_text(text_: str, *, user_id: int, chat_type: str = "private",
              chat_id: int | None = None):
    message = SimpleNamespace(
        chat_id=chat_id or user_id, message_id=700, text=text_,
        reply_text=AsyncMock())
    return SimpleNamespace(
        effective_message=message,
        callback_query=None,
        effective_chat=SimpleNamespace(id=chat_id or user_id,
                                       type=chat_type),
        effective_user=SimpleNamespace(id=user_id),
    )


class _SearchApi:
    """`search` comes from the test's groups (or raises); everything else
    is the real client pointed at the fake upstream."""

    def __init__(self, real=None, *, songs=None, artists=None,
                 playlists=None, error=None):
        self._real = real
        self.songs = songs if songs is not None else []
        self.artists = artists if artists is not None else []
        self.playlists = playlists if playlists is not None else []
        self.error = error
        self.search_calls: list[str] = []

    async def search(self, query: str) -> dict:
        self.search_calls.append(query)
        if self.error is not None:
            raise self.error
        return {"query": query, "songs": list(self.songs),
                "artists": list(self.artists),
                "playlists": list(self.playlists)}

    def __getattr__(self, name):
        return getattr(self._real, name)


def _search_groups() -> tuple[list, list, list]:
    """5 songs / 4 artists / 3 playlists: two local pages of 3/2/2."""
    songs = [_item(i, title=f"Song {i}", artist=f"Singer {i}")
             for i in range(1, 6)]
    artists = [{"name": "Sasy" if i == 1 else f"Artist {i}",
                "followers": 10, "photo": None} for i in range(1, 5)]
    playlists = [{"id": f"pl{i}", "title": f"Playlist {i}",
                  "owner": "By Radio Javan", "count": 10,
                  "cover_url": None} for i in range(1, 4)]
    return songs, artists, playlists


def _search_token(markup, prefix: str = "rj:results:") -> str:
    return _find(markup, prefix).split(":")[2]


async def test_search_menu_opens_the_prompt_and_cancel_returns_home(rj_user):
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)

    state = await radiojavan.on_rj_search(
        make_callback("rj:search", user_id=rj_user), context)

    assert state == radiojavan.RJ_SEARCH_STATE
    assert context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] == (rj_user, 600)
    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_PROMPT in text
    assert _callbacks(markup) == ["rj:sxc"]
    assert len(markup.inline_keyboard) <= 8

    state = await radiojavan.on_rj_search_cancel(
        make_callback("rj:sxc", user_id=rj_user), context)

    assert state == radiojavan.HOME_STATE
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data
    text, markup = _last_edit(bot)
    assert text == copy.RJ_MENU_BODY
    assert "rj:search" in _callbacks(markup)


async def test_search_cancel_command_stops_searching_without_task_cancel(
        rj_user):
    """/cancel inside the prompt means "stop searching" — it must not
    touch the task registry (it is registered before the task command)."""
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 999)
    update = make_text("/cancel", user_id=rj_user)

    state = await radiojavan.on_rj_search_cancel_command(update, context)

    assert state == radiojavan.HOME_STATE
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data
    edited = bot.edit_message_text.await_args.kwargs
    assert edited["message_id"] == 999
    assert edited["text"] == copy.RJ_MENU_BODY
    assert get_registry(context).active_for(rj_user) == []
    update.effective_message.reply_text.assert_awaited_once()


async def test_search_text_renders_grouped_results_from_one_call(rj_user):
    songs, artists, playlists = _search_groups()
    api = _SearchApi(None, songs=songs, artists=artists,
                     playlists=playlists)
    bot = make_bot()
    context = make_context(api, bot)
    await radiojavan.on_rj_search(
        make_callback("rj:search", user_id=rj_user), context)

    state = await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)

    assert state == radiojavan.HOME_STATE
    assert api.search_calls == ["Sasy"]
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data
    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=1, pages=2) in text
    # 3 songs, 2 artists, 2 playlists on page 1
    for n in (1, 2, 3):
        assert f"{n}. Song {n}" in text
    assert "4. Song 4" not in text
    assert copy.RJ_SEARCH_ARTISTS in text and "Artist 2" in text
    assert "Artist 3" not in text
    assert copy.RJ_SEARCH_PLAYLISTS in text and "Playlist 2" in text
    assert "Playlist 3" not in text
    assert "http" not in text
    assert len(markup.inline_keyboard) <= 8
    cbs = _callbacks(markup)
    token = _search_token(markup)
    for i in (1, 2, 3):
        assert f"rj:row:{token}:{i}" in cbs
        assert f"rj:d:{token}:{i}" in cbs
    assert len([cb for cb in cbs if cb.startswith("rj:ar:")]) == 2
    assert len([cb for cb in cbs if cb.startswith("rj:pl:")]) == 2
    assert f"rj:results:{token}:2" in cbs
    assert "rj:newsearch" in cbs and "rj:menu" in cbs
    for cb in cbs:
        assert len(cb.encode("utf-8")) <= 64
    # the snapshot keeps the FULL groups; the page slices 3/2/2
    entry = get_token_store(context, radiojavan.RJ_STORE).get(token)
    assert entry["kind"] == "search" and entry["query"] == "Sasy"
    assert (len(entry["songs"]), len(entry["artists"]),
            len(entry["playlists"])) == (5, 4, 3)
    assert entry["page"] == 1
    assert entry["page_size"] == {"songs": 3, "artists": 2, "playlists": 2}
    assert entry["tg_id"] == rj_user


async def test_search_sasy_against_the_real_upstream(rj_upstream, rj_user):
    """The 001 fake's `search_sasy.json` over the real client: grouped
    page 1 (3 songs, 1 artist, 2 playlists) and page 2 from the freeze."""
    bot = make_bot()
    context = make_context(rj_upstream.client, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)

    state = await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)

    assert state == radiojavan.HOME_STATE
    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=1, pages=2) in text
    assert "1. Marmoolak — Sasy" in text
    assert "3. Maman Mano Bebakhsh — Sasy" in text
    assert "4. Baradarane Leila" not in text
    assert copy.RJ_SEARCH_ARTISTS in text and "🎤 Sasy" in text
    assert copy.RJ_SEARCH_PLAYLISTS in text and "🎼 Best of Sasy" in text
    assert "🎼 sasy mankan" in text
    assert "http" not in text
    assert len(markup.inline_keyboard) == 7
    assert len(markup.inline_keyboard) <= 8

    await radiojavan.on_rj_results(
        make_callback(f"rj:results:{_search_token(markup)}:2",
                      user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=2, pages=2) in text
    assert "1. Baradarane Leila — Sasy" in text
    assert "2. Tehran Tokyo — Sasy" in text
    assert copy.RJ_SEARCH_ARTISTS not in text  # one artist: no page-2 group
    assert copy.RJ_SEARCH_PLAYLISTS not in text
    assert "http" not in text


async def test_search_play_and_detail_back_use_the_search_snapshot(
        rj_upstream, rj_user):
    """A search row plays the audio carrying the results keyboard (the
    same frozen snapshot), and its song card's Back returns to the very
    results page (R5/R11)."""
    songs = [_item(1, sid="160886", title="Zakaria", artist="Sasy")]
    api = _SearchApi(rj_upstream.client, songs=songs)
    bot = make_bot()
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)
    await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)
    _, markup = _last_edit(bot)
    row_cb = _find(markup, "rj:row:")

    await radiojavan.on_rj_row(
        make_callback(row_cb, user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    assert not task.worker.done()
    await task.worker

    assert task.status == "done" and task.note == "sent"
    assert bot.send_audio.await_count == 1
    carried = _callbacks(bot.send_audio.await_args.kwargs["reply_markup"])
    assert row_cb in carried
    assert "rj:newsearch" in carried and "rj:menu" in carried
    db = SessionLocal()
    try:
        assert db.query(Track).filter(
            Track.tg_id == rj_user,
            Track.track_key.like("rj:%"),
        ).count() == 0
    finally:
        db.close()

    await radiojavan.on_rj_detail_open(
        make_callback(_find(markup, "rj:d:"), user_id=rj_user), context)
    text, detail_markup = _last_edit(bot)
    assert "Zakaria" in text and copy.RJ_DETAIL_SOURCE in text

    await radiojavan.on_rj_detail(
        make_callback(_find(detail_markup, "rj:back:"), user_id=rj_user),
        context)

    text, _ = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=1, pages=1) in text


async def test_search_hostile_query_and_strings_render_escaped(rj_user):
    songs = [_item(1, title="A <b> & B", artist="X & Y")]
    api = _SearchApi(None, songs=songs)
    bot = make_bot()
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)

    await radiojavan.on_rj_search_text(
        make_text("<b>q & r", user_id=rj_user), context)

    text, _ = _last_edit(bot)
    assert "<b>q &amp; r" not in text and "<b>q & r" not in text
    assert "&lt;b&gt;q &amp; r" in text
    assert "A &lt;b&gt; &amp; B" in text
    assert "A <b> & B" not in text
    assert "http" not in text


async def test_search_results_page_two_slices_the_freeze(rj_user):
    songs, artists, playlists = _search_groups()
    api = _SearchApi(None, songs=songs, artists=artists,
                     playlists=playlists)
    bot = make_bot()
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)
    await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)
    _, markup = _last_edit(bot)

    await radiojavan.on_rj_results(
        make_callback(f"rj:results:{_search_token(markup)}:2",
                      user_id=rj_user), context)

    assert api.search_calls == ["Sasy"]  # the page reads the freeze
    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=2, pages=2) in text
    assert "1. Song 4" in text and "2. Song 5" in text
    assert "Song 3" not in text
    assert "Artist 3" in text and "Artist 4" in text
    assert "Artist 1" not in text
    assert "Playlist 3" in text and "Playlist 1" not in text
    cbs = _callbacks(markup)
    token = _search_token(markup)
    assert len([cb for cb in cbs if cb.startswith(f"rj:row:{token}:")]) == 2
    assert f"rj:results:{token}:1" in cbs   # Prev
    assert f"rj:results:{token}:3" not in cbs  # Next stayed bounded
    # each artist button carries back to the page it was opened from
    artist_cb = _find(markup, "rj:ar:")
    artist_token = artist_cb.split(":")[2]
    snap = get_token_store(context, radiojavan.RJ_STORE).get(artist_token)
    assert snap["back"] == {"token": token, "page": 2}


async def test_search_results_out_of_range_stale_and_foreign_toast(rj_user):
    songs, artists, playlists = _search_groups()
    context = make_context(_SearchApi(None, songs=songs, artists=artists,
                                      playlists=playlists), make_bot())
    token = get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "search", "query": "Sasy", "songs": songs,
         "artists": artists, "playlists": playlists, "page": 1,
         "page_size": dict(radiojavan.RJ_SEARCH_PAGE_SIZE),
         "tg_id": rj_user},
        radiojavan.RJ_TTL_SECONDS,
    )
    foreign = get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "search", "query": "x", "songs": [], "artists": [],
         "playlists": [], "page": 1,
         "page_size": dict(radiojavan.RJ_SEARCH_PAGE_SIZE),
         "tg_id": _fresh_tg_id()},
        radiojavan.RJ_TTL_SECONDS,
    )

    bad = make_callback(f"rj:results:{token}:3", user_id=rj_user)
    await radiojavan.on_rj_results(bad, context)
    bad.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_BAD_PAGE)
    assert context.bot.edit_message_text.await_count == 0

    stale = make_callback("rj:results:deadbeef:1", user_id=rj_user)
    await radiojavan.on_rj_results(stale, context)
    stale.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)

    other = make_callback(f"rj:results:{foreign}:1", user_id=rj_user)
    await radiojavan.on_rj_results(other, context)
    other.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert context.bot.edit_message_text.await_count == 0


async def test_search_artist_button_opens_the_card_and_back_to_results(
        rj_upstream, rj_user):
    songs, artists, playlists = _search_groups()
    api = _SearchApi(rj_upstream.client, songs=songs, artists=artists,
                     playlists=playlists)
    bot = make_bot()
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)
    await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)
    _, markup = _last_edit(bot)
    results_token = _search_token(markup)
    artist_cb = _find(markup, "rj:ar:")
    artist_token = artist_cb.split(":")[2]
    assert get_token_store(context, radiojavan.RJ_STORE).get(
        artist_token)["back"] == {"token": results_token, "page": 1}

    await radiojavan.on_rj_artist(
        make_callback(artist_cb, user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "Sasy" in text and "290,126 followers" in text
    assert "1. Zakaria — Sasy" in text
    assert len(markup.inline_keyboard) <= 8
    assert api.search_calls == ["Sasy"]
    await radiojavan.on_rj_detail(
        make_callback(_find(markup, "rj:back:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=1, pages=2) in text
    assert api.search_calls == ["Sasy"]  # Back never refetches


async def test_search_no_matches_card_and_new_search_reenters(rj_user):
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)

    state = await radiojavan.on_rj_search_text(
        make_text("nomatch", user_id=rj_user), context)

    assert state == radiojavan.HOME_STATE
    text, markup = _last_edit(bot)
    assert text == copy.RJ_SEARCH_NO_MATCHES.format(query="nomatch")
    assert "rj:newsearch" in _callbacks(markup)
    assert "rj:menu" in _callbacks(markup)

    state = await radiojavan.on_rj_search_new(
        make_callback("rj:newsearch", user_id=rj_user), context)

    assert state == radiojavan.RJ_SEARCH_STATE
    assert context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] == (rj_user, 600)
    text, _ = _last_edit(bot)
    assert copy.RJ_SEARCH_PROMPT in text


async def test_search_too_long_stays_in_state_and_empty_text_is_ignored(
        rj_user):
    api = _SearchApi(None)
    bot = make_bot()
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)

    state = await radiojavan.on_rj_search_text(
        make_text("a" * 101, user_id=rj_user), context)

    assert state == radiojavan.RJ_SEARCH_STATE
    assert api.search_calls == []
    text, _ = _last_edit(bot)
    assert copy.RJ_SEARCH_TOO_LONG in text
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 600
    assert context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] == (rj_user, 600)

    renders = bot.edit_message_text.await_count
    state = await radiojavan.on_rj_search_text(
        make_text("   ", user_id=rj_user), context)

    assert state == radiojavan.RJ_SEARCH_STATE
    assert api.search_calls == []
    assert bot.edit_message_text.await_count == renders


async def test_search_media_link_hands_off_and_leaves_the_state(
        monkeypatch, rj_user):
    from bot.conversations import main as conv_main
    handed = []

    async def fake_handle_link(update, context):
        handed.append(update)
    monkeypatch.setattr(conv_main.dispatch, "handle_link", fake_handle_link)
    context = make_context(_SearchApi(None), make_bot())
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)
    update = make_text("https://open.spotify.com/track/abc", user_id=rj_user)

    state = await conv_main._rj_search_link(update, context)

    assert state == radiojavan.HOME_STATE
    assert handed == [update]
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data


async def test_group_tap_on_search_toasts_and_enters_nothing(rj_user):
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)
    update = make_callback("rj:search", user_id=rj_user, chat_type="group")

    state = await radiojavan.on_rj_search(update, context)

    assert state == radiojavan.HOME_STATE
    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_PRIVATE)
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data
    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 0


async def test_search_failure_is_one_honest_line_with_new_search(rj_user):
    from web.rj_client import RjUnavailable

    bot = make_bot()
    api = _SearchApi(None, error=RjUnavailable())
    context = make_context(api, bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 600)

    state = await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)

    assert state == radiojavan.HOME_STATE
    assert api.search_calls == ["Sasy"]
    text, markup = _last_edit(bot)
    assert text == RjUnavailable.message
    assert "rj:newsearch" in _callbacks(markup)
    assert "rj:menu" in _callbacks(markup)
    assert "http" not in text
    assert radiojavan.RJ_SEARCH_CARD_KEY not in context.user_data


def test_keyboards_stay_within_row_and_payload_budgets():
    markups = [
        keyboards.rj_menu_keyboard("https://app.test/radiojavan"),
        keyboards.rj_feed_keyboard(
            "abcd1234", page=1, pages=3, count=5, more_available=False),
        keyboards.rj_feed_keyboard(
            "abcd1234", page=3, pages=3, count=5, more_available=True),
        keyboards.rj_no_more_keyboard("trending"),
        keyboards.rj_error_keyboard("trending", 1),
        keyboards.rj_entity_keyboard("abcd1234", page=2, pages=3, count=5),
        keyboards.rj_detail_keyboard(
            "abcd1234", artist_token="ef567890",
            web_app_url="https://app.test/radiojavan"),
        keyboards.rj_detail_keyboard("abcd1234", saving=True),
        keyboards.rj_detail_keyboard("abcd1234", saved=True),
        keyboards.rj_back_keyboard("abcd1234"),
        keyboards.rj_search_prompt_keyboard(),
        keyboards.rj_search_new_keyboard(),
        keyboards.rj_search_results_keyboard(
            "abcd1234", page=1, pages=3, song_count=3,
            artist_tokens=(("Sasy", "ef567890"), ("Arash", "ef567891")),
            playlist_tokens=(("Best of Sasy", "ef567892"),)),
    ]
    patterns = [
        rj_patterns.RJ_MENU_CALLBACK,
        rj_patterns.RJ_SEARCH_CALLBACK,
        rj_patterns.RJ_SEARCH_NEW_CALLBACK,
        rj_patterns.RJ_SEARCH_CANCEL_CALLBACK,
        rj_patterns.RJ_SEARCH_RESULTS_CALLBACK_PATTERN,
        rj_patterns.RJ_FEED_CALLBACK_PATTERN,
        rj_patterns.RJ_PAGE_CALLBACK_PATTERN,
        rj_patterns.RJ_MORE_CALLBACK_PATTERN,
        rj_patterns.RJ_ROW_CALLBACK_PATTERN,
        rj_patterns.RJ_DETAIL_OPEN_CALLBACK_PATTERN,
        rj_patterns.RJ_DETAIL_CALLBACK_PATTERN,
        rj_patterns.RJ_ARTIST_CALLBACK_PATTERN,
        rj_patterns.RJ_PLAYLIST_CALLBACK_PATTERN,
    ]
    for markup in markups:
        assert len(markup.inline_keyboard) <= 8
        for cb in _callbacks(markup):
            assert len(cb.encode("utf-8")) <= 64
            assert any(re.match(pattern, cb) for pattern in patterns), cb


def test_detail_patterns_are_pinned_and_anchored():
    assert re.match(rj_patterns.RJ_DETAIL_CALLBACK_PATTERN,
                    "rj:play:abcd1234")
    assert re.match(rj_patterns.RJ_DETAIL_CALLBACK_PATTERN,
                    "rj:save:abcd1234")
    assert re.match(rj_patterns.RJ_DETAIL_CALLBACK_PATTERN,
                    "rj:back:abcd1234")
    # anchored: no extra payload rides a detail action
    assert not re.match(rj_patterns.RJ_DETAIL_CALLBACK_PATTERN,
                        "rj:save:abcd1234:1")
    assert re.match(rj_patterns.RJ_DETAIL_OPEN_CALLBACK_PATTERN,
                    "rj:d:abcd1234:5")
    assert re.match(rj_patterns.RJ_ARTIST_CALLBACK_PATTERN, "rj:ar:abcd1234")
    assert re.match(rj_patterns.RJ_PLAYLIST_CALLBACK_PATTERN,
                    "rj:pl:abcd1234")
    # typed search (U3): the pager is tokenized and anchored; the prompt
    # entry never shadows its exits (no shared prefix)
    assert re.match(rj_patterns.RJ_SEARCH_RESULTS_CALLBACK_PATTERN,
                    "rj:results:abcd1234:2")
    assert not re.match(rj_patterns.RJ_SEARCH_RESULTS_CALLBACK_PATTERN,
                        "rj:results:abcd1234")
    assert not re.match(rj_patterns.RJ_SEARCH_CALLBACK, "rj:newsearch")
    assert not re.match(rj_patterns.RJ_SEARCH_CALLBACK, "rj:sxc")


async def test_search_freeze_keeps_at_most_ten_songs(rj_user):
    """PLAN §4.3: the freeze is 10/10/10 — a 20-song upstream answer is
    clipped once, and every page slices from that same 10-song freeze."""
    songs = [_item(i, title=f"Song {i}") for i in range(1, 21)]
    api = _SearchApi(songs=songs)
    bot = make_bot()
    context = make_context(api, bot)

    await radiojavan.on_rj_search(
        make_callback("rj:search", user_id=rj_user), context)
    await radiojavan.on_rj_search_text(
        make_text("Sasy", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=1, pages=4) in text
    entry = get_token_store(context, radiojavan.RJ_STORE).get(
        _search_token(markup))
    assert len(entry["songs"]) == 10


async def test_entering_search_edits_the_tapped_card_not_a_stale_ref(
        rj_user):
    """A ref left behind by an interrupted prompt must not move the new
    prompt to an old message (the tap would look dead)."""
    bot = make_bot()
    context = make_context(_SearchApi(), bot)
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (rj_user, 999)

    update = make_callback("rj:search", user_id=rj_user)
    state = await radiojavan.on_rj_search(update, context)

    assert state == radiojavan.RJ_SEARCH_STATE
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 600
    assert context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] == (rj_user, 600)


async def test_rj_page_on_a_search_token_is_stale(rj_user):
    """Only `rj:results` pages a freeze; a crafted `rj:page` on a search
    snapshot renders nothing."""
    bot = make_bot()
    context = make_context(_SearchApi(songs=[_item(1)]), bot)
    token = get_token_store(context, radiojavan.RJ_STORE).put(
        {"kind": "search", "query": "q", "songs": [_item(1)],
         "artists": [], "playlists": [], "page": 1,
         "page_size": dict(radiojavan.RJ_SEARCH_PAGE_SIZE),
         "tg_id": rj_user},
        radiojavan.RJ_TTL_SECONDS)

    update = make_callback(f"rj:page:{token}:2", user_id=rj_user)
    await radiojavan.on_rj_page(update, context)

    update.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)
    assert bot.edit_message_text.await_count == 0


def test_search_cancel_sits_before_the_task_cancel_command():
    """In-state /cancel means "stop searching": the conversation must
    register it before the shared task verb."""
    from bot.conversations.main import main_conversation_handler
    from bot.handlers import tasks as tasks_handler

    conversation = main_conversation_handler()
    handlers = conversation.states[radiojavan.RJ_SEARCH_STATE]
    commands = [h for h in handlers
                if h.__class__.__name__ == "CommandHandler"]
    cancel_commands = [h for h in commands
                       if "cancel" in getattr(h, "commands", ())]
    assert len(cancel_commands) == 2
    assert cancel_commands[0].callback is (radiojavan.on_rj_search_cancel_command)
    index = handlers.index(cancel_commands[0])
    assert index < handlers.index(next(
        h for h in handlers if getattr(h, "callback", None)
        is tasks_handler.on_cancel_command))


# ---------------------------------------------------------------------------
# R6 / R7 / R11 — artist and playlist cards (U4)
# ---------------------------------------------------------------------------

async def _open_results(context, bot, user_id: int,
                        query: str = "Sasy"):
    """Drive the typed search once and return the page-1 results markup."""
    context.user_data[radiojavan.RJ_SEARCH_CARD_KEY] = (user_id, 600)
    await radiojavan.on_rj_search_text(
        make_text(query, user_id=user_id), context)
    return _last_edit(bot)[1]


def _entity_snapshot(context, callback: str) -> dict:
    token = callback.split(":")[2]
    return get_token_store(context, radiojavan.RJ_STORE).get(token)


async def test_artist_card_from_results_has_hero_rows_and_plays(
        rj_upstream, rj_user):
    """R6: a search artist opens a hero (escaped name + followers) and
    five numbered songs; `▶ 1` plays the first and `⋯ 1` opens the song
    card, whose Back returns to the artist card."""
    hostile = "A <b> & B"
    songs = [_item(1, sid="160886", title="Zakaria", artist="Sasy")]
    songs += [_item(i, artist="Sasy") for i in range(2, 6)]
    api = _SearchApi(rj_upstream.client,
                     artists=[{"name": hostile, "followers": 10,
                               "photo": None}])
    api.artist = AsyncMock(return_value={
        "name": hostile, "followers": 290126, "songs": songs})
    bot = make_bot()
    context = make_context(api, bot)
    results = await _open_results(context, bot, rj_user)

    await radiojavan.on_rj_artist(
        make_callback(_find(results, "rj:ar:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "A &lt;b&gt; &amp; B" in text and "A <b> & B" not in text
    assert "290,126 followers" in text
    for n in range(1, 6):
        assert f"{n}. " in text
    assert "6. " not in text
    assert "http" not in text
    assert len(markup.inline_keyboard) <= 8
    assert all(len(cb.encode("utf-8")) <= 64 for cb in _callbacks(markup))

    # U4 snapshot shape: items/page/page_size/sub/back, all present
    snap = _entity_snapshot(context, _find(markup, "rj:row:"))
    assert snap["kind"] == "artist"
    assert (snap["page"], snap["page_size"]) == (1, 5)
    assert snap["sub"] == "290,126 followers"
    assert len(snap["items"]) == 5
    assert snap["back"] and snap["back"]["token"]

    row_cb = _find(markup, "rj:row:")
    await radiojavan.on_rj_row(
        make_callback(row_cb, user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "done" and task.note == "sent"
    assert task.input == "160886"
    assert bot.send_audio.await_count == 1
    assert bot.send_audio.await_args.kwargs["title"] == "Zakaria"
    carried = _callbacks(bot.send_audio.await_args.kwargs["reply_markup"])
    assert any(cb.startswith("rj:row:") for cb in carried)
    assert any(cb.startswith("rj:back:") for cb in carried)
    assert "rj:menu" in carried

    await radiojavan.on_rj_detail_open(
        make_callback(_find(markup, "rj:d:"), user_id=rj_user), context)
    text, detail_markup = _last_edit(bot)
    assert "Zakaria" in text and copy.RJ_DETAIL_SOURCE in text

    # the song card's Back returns to the artist card (not the feed)
    await radiojavan.on_rj_detail(
        make_callback(_find(detail_markup, "rj:back:"), user_id=rj_user),
        context)
    text, back_markup = _last_edit(bot)
    assert "A &lt;b&gt; &amp; B" in text and "290,126 followers" in text
    assert any(cb.startswith("rj:row:") for cb in _callbacks(back_markup))
    # Back re-renders the freeze: exactly one upstream artist call so far
    api.artist.assert_awaited_once_with(hostile)


async def test_playlist_card_from_results_shows_owner_count_and_plays_third(
        rj_upstream, rj_user):
    """R6: the search playlist opens title/owner/count and its ordered
    items; `▶ 3` plays the third one (only that id is playable)."""
    items = [
        _item(1, sid="111111", title="First"),
        _item(2, sid="222222", title="Second"),
        _item(3, sid="160886", title="Third"),
    ]
    api = _SearchApi(rj_upstream.client, playlists=[{
        "id": "fa1b2a5c347f", "title": "Best of Sasy",
        "owner": "By Radio Javan", "count": 32, "cover_url": None}])
    api.playlist = AsyncMock(return_value={
        "id": "fa1b2a5c347f", "title": "Best of Sasy",
        "owner": "By Radio Javan", "count": 32, "items": items})
    bot = make_bot()
    context = make_context(api, bot)
    results = await _open_results(context, bot, rj_user)

    await radiojavan.on_rj_playlist(
        make_callback(_find(results, "rj:pl:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "Best of Sasy" in text
    assert "By Radio Javan · 32 songs" in text
    assert "1. First" in text and "3. Third" in text
    assert "http" not in text
    api.playlist.assert_awaited_once_with("fa1b2a5c347f")

    snap = _entity_snapshot(context, _find(markup, "rj:row:"))
    assert snap["kind"] == "playlist"
    assert snap["title"] == "Best of Sasy" and snap["count"] == 32
    assert snap["sub"] == "By Radio Javan · 32 songs"
    assert [i["title"] for i in snap["items"]] == ["First", "Second", "Third"]
    assert snap["back"] and snap["back"]["page"] == 1

    token = _find(markup, "rj:row:").split(":")[2]
    await radiojavan.on_rj_row(
        make_callback(f"rj:row:{token}:3", user_id=rj_user), context)
    task = get_registry(context).active_for(rj_user)[0]
    await task.worker

    assert task.status == "done" and task.note == "sent"
    assert task.input == "160886"  # the third item, not the first two


async def test_playlist_card_escapes_and_tolerates_a_structured_owner(
        rj_upstream, rj_user):
    """R6/R7: title/owner are upstream data (escaped); a structured
    `created_by` from a lite search row must not crash the card, and the
    count alone is still honest."""
    items = [_item(1, sid="160886", title="Zakaria")]
    api = _SearchApi(rj_upstream.client, playlists=[{
        "id": "fa1b2a5c347f", "title": "A <b> & B",
        "owner": {"name": "By RJ"}, "count": 3, "cover_url": None}])
    api.playlist = AsyncMock(return_value={
        "id": "fa1b2a5c347f", "title": "A <b> & B",
        "owner": {"name": "By RJ"}, "count": 3, "items": items})
    bot = make_bot()
    context = make_context(api, bot)
    results = await _open_results(context, bot, rj_user)

    await radiojavan.on_rj_playlist(
        make_callback(_find(results, "rj:pl:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "A &lt;b&gt; &amp; B" in text and "A <b> & B" not in text
    assert "3 songs" in text
    assert len(markup.inline_keyboard) <= 8
    assert all(len(cb.encode("utf-8")) <= 64 for cb in _callbacks(markup))


async def test_entity_paging_reads_the_freeze_and_bad_page_toasts(
        rj_upstream, rj_user):
    """R11: >5 items pages locally from the fetched freeze (no second
    artist call); an out-of-range page toasts and renders nothing."""
    songs = [_item(i) for i in range(1, 7)]
    api = _SearchApi(rj_upstream.client,
                     artists=[{"name": "Sasy", "followers": None,
                               "photo": None}])
    api.artist = AsyncMock(return_value={
        "name": "Sasy", "followers": None, "songs": songs})
    bot = make_bot()
    context = make_context(api, bot)
    results = await _open_results(context, bot, rj_user)
    await radiojavan.on_rj_artist(
        make_callback(_find(results, "rj:ar:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "5. Song 5" in text and "Song 6" not in text
    page_cb = _find(markup, "rj:page:")
    assert page_cb.endswith(":2")

    await radiojavan.on_rj_page(
        make_callback(page_cb, user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert "6. Song 6" in text and "Song 1 " not in text
    assert api.artist.await_count == 1  # the page read the freeze

    token = _find(markup, "rj:page:").split(":")[2]
    renders = bot.edit_message_text.await_count
    bad = make_callback(f"rj:page:{token}:3", user_id=rj_user)
    await radiojavan.on_rj_page(bad, context)

    bad.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_BAD_PAGE)
    assert bot.edit_message_text.await_count == renders
    assert api.artist.await_count == 1


async def test_entity_back_from_results_page_two_returns_to_page_two(
        rj_upstream, rj_user):
    """U4: an entity opened on results page 2 returns to that page from
    the freeze — no second search call."""
    songs, artists, playlists = _search_groups()
    api = _SearchApi(rj_upstream.client, songs=songs, artists=artists,
                     playlists=playlists)
    api.artist = AsyncMock(return_value={
        "name": "Sasy", "followers": 290126,
        "songs": [_item(1, sid="160886")]})
    bot = make_bot()
    context = make_context(api, bot)
    results = await _open_results(context, bot, rj_user)
    results_token = _search_token(results)

    await radiojavan.on_rj_results(
        make_callback(f"rj:results:{results_token}:2", user_id=rj_user),
        context)
    text, markup = _last_edit(bot)
    assert "Artist 3" in text
    artist_cb = _find(markup, "rj:ar:")
    assert _entity_snapshot(context, artist_cb)["back"]["page"] == 2

    await radiojavan.on_rj_artist(
        make_callback(artist_cb, user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert "Sasy" in text
    snap = _entity_snapshot(context, _find(markup, "rj:row:"))
    assert snap["back"]["page"] == 2

    await radiojavan.on_rj_detail(
        make_callback(_find(markup, "rj:back:"), user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_SEARCH_RESULTS_HEAD.format(
        query="Sasy", page=2, pages=2) in text
    assert "Artist 3" in text
    assert api.search_calls == ["Sasy"]  # Back never re-runs the search
    assert api.artist.await_count == 1


async def test_empty_artist_and_playlist_render_no_songs_plus_back(rj_user):
    bot = make_bot()
    api = _SearchApi(None)
    api.artist = AsyncMock(return_value={
        "name": "Sasy", "followers": None, "songs": []})
    api.playlist = AsyncMock(return_value={
        "id": "fa1b2a5c347f", "title": "Empty", "owner": None,
        "count": None, "items": []})
    context = make_context(api, bot)
    artist_token = radiojavan._put_artist_snapshot(
        context, rj_user, name="Sasy", title="Sasy", items=[], page=1,
        back=None)
    playlist_token = radiojavan._put_playlist_snapshot(
        context, rj_user, playlist_id="fa1b2a5c347f", title="Empty",
        owner=None, count=None, items=[], page=1, back=None)

    await radiojavan.on_rj_artist(
        make_callback(f"rj:ar:{artist_token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_ARTIST_NO_SONGS in text and "Sasy" in text
    cbs = _callbacks(markup)
    assert any(cb.startswith("rj:back:") for cb in cbs)
    assert "rj:menu" in cbs
    assert not any(cb.startswith(("rj:row:", "rj:d:")) for cb in cbs)

    await radiojavan.on_rj_playlist(
        make_callback(f"rj:pl:{playlist_token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert copy.RJ_PLAYLIST_NO_SONGS in text
    cbs = _callbacks(markup)
    assert any(cb.startswith("rj:back:") for cb in cbs)
    assert "rj:menu" in cbs
    assert not any(cb.startswith(("rj:row:", "rj:d:")) for cb in cbs)
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_upstream_entity_failure_is_one_honest_line_plus_back(rj_user):
    from web.rj_client import RjNotFound, RjTimeout

    bot = make_bot()
    api = _SearchApi(None)
    api.artist = AsyncMock(side_effect=RjNotFound())
    api.playlist = AsyncMock(side_effect=RjTimeout())
    context = make_context(api, bot)
    artist_token = radiojavan._put_artist_snapshot(
        context, rj_user, name="Nobody", title="Nobody", items=[], page=1,
        back=None)
    playlist_token = radiojavan._put_playlist_snapshot(
        context, rj_user, playlist_id="f00000000000", title="Gone",
        owner=None, count=None, items=[], page=1, back=None)

    await radiojavan.on_rj_artist(
        make_callback(f"rj:ar:{artist_token}", user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert text == RjNotFound.message
    assert any(cb.startswith("rj:back:") for cb in _callbacks(markup))
    assert not any(cb.startswith(("rj:row:", "rj:d:"))
                   for cb in _callbacks(markup))

    await radiojavan.on_rj_playlist(
        make_callback(f"rj:pl:{playlist_token}", user_id=rj_user), context)
    text, markup = _last_edit(bot)
    assert text == RjTimeout.message
    assert any(cb.startswith("rj:back:") for cb in _callbacks(markup))
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_entity_trust_boundary_and_row_bounds(rj_user):
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)
    other = _fresh_tg_id()
    foreign = radiojavan._put_artist_snapshot(
        context, other, name="Sasy", title="Sasy", items=[_item(1)], page=1,
        back=None)
    own = radiojavan._put_artist_snapshot(
        context, rj_user, name="Sasy", title="Sasy",
        items=[_item(i) for i in range(1, 7)], page=2, back=None)
    playlist = radiojavan._put_playlist_snapshot(
        context, rj_user, playlist_id="fa1b2a5c347f", title="P", owner=None,
        count=None, items=[_item(1)], page=1, back=None)

    foreign_tap = make_callback(f"rj:ar:{foreign}", user_id=rj_user)
    await radiojavan.on_rj_artist(foreign_tap, context)
    foreign_tap.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)

    wrong_kind = make_callback(f"rj:ar:{playlist}", user_id=rj_user)
    await radiojavan.on_rj_artist(wrong_kind, context)
    wrong_kind.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_STALE)

    group_tap = make_callback(f"rj:ar:{own}", user_id=rj_user,
                              chat_type="group")
    await radiojavan.on_rj_artist(group_tap, context)
    group_tap.callback_query.answer.assert_awaited_once_with(
        copy.TOAST_RJ_PRIVATE)

    # page 2 of 6 items renders one row: a crafted index 2 is stale
    row = make_callback(f"rj:row:{own}:2", user_id=rj_user)
    await radiojavan.on_rj_row(row, context)
    row.callback_query.answer.assert_awaited_once_with(copy.TOAST_RJ_STALE)

    assert bot.edit_message_text.await_count == 0
    assert bot.send_message.await_count == 0
    assert bot.send_audio.await_count == 0
    assert get_registry(context).active_for(rj_user) == []


async def test_entity_expired_origin_falls_back_to_the_menu(rj_user):
    """U4: a dead Back origin renders the menu — never a guessed list."""
    bot = make_bot()
    context = make_context(_SearchApi(None), bot)
    token = radiojavan._put_artist_snapshot(
        context, rj_user, name="Sasy", title="Sasy", items=[_item(1)],
        page=1, back={"token": "deadbeef", "page": 2})

    await radiojavan.on_rj_detail(
        make_callback(f"rj:back:{token}", user_id=rj_user), context)

    text, markup = _last_edit(bot)
    assert text == copy.RJ_MENU_BODY
    assert any(cb.startswith("rj:feed:") for cb in _callbacks(markup))


# ---------------------------------------------------------------------------
# U7 — the chat copy deck is pinned, key by key
# ---------------------------------------------------------------------------

# Every user-facing chat string this cycle added. Values are exact: a
# wording change has to update the deck and this table together. The
# exhaustive check at the end means a NEW RJ_* key cannot ship unpinned.
CHAT_COPY = {
    # menu / feeds (U1)
    "RJ_MENU_BODY": (
        "🎧 <b>RadioJavan</b>\n\n"
        "Browse featured, trending and popular songs and play anything "
        "right here in chat."
    ),
    "RJ_GROUP_LINE": (
        "RadioJavan browsing works in a private chat — open the bot to "
        "explore."
    ),
    "RJ_OPEN_BUTTON": "Open RadioJavan",
    "RJ_NO_MORE": (
        "<b>No more songs.</b>\n\n"
        "That's the end of this feed."
    ),
    "RJ_SEND_FAILED": "The song didn't send. Try again.",
    "RJ_FEED_FEATURED": "Featured",
    "RJ_FEED_TRENDING": "Trending",
    "RJ_FEED_POPULAR": "Popular",
    "RJ_FEED_HEAD": "<b>{title}</b> · page {page}/{pages}",
    "RJ_TRACK_LINE": "{n}. {title}",
    "RJ_TRACK_LINE_ARTIST": "{n}. {title} — {artist}",
    # song card (U2)
    "RJ_DETAIL_HEAD": "🎵 <b>{title}</b>",
    "RJ_DETAIL_ARTIST": "🎤 {artist}",
    "RJ_DETAIL_ALBUM": "📀 {album}",
    "RJ_DETAIL_DURATION": "⏱ {duration}",
    "RJ_DETAIL_SOURCE": "RadioJavan",
    "RJ_DETAIL_SAVING": "⏳ Saving…",
    "RJ_DETAIL_SAVED": "✅ Saved to My music.",
    "RJ_DETAIL_SAVE_FAILED": "⚠️ {error}",
    # artist / playlist cards (U2/U4)
    "RJ_ARTIST_HEAD": "🎤 <b>{name}</b>",
    "RJ_ARTIST_FOLLOWERS": "{count} followers",
    "RJ_ARTIST_NO_SONGS": "No songs here.",
    "RJ_PLAYLIST_HEAD": "🎼 <b>{title}</b>",
    "RJ_PLAYLIST_META": "{owner} · {count} songs",
    "RJ_PLAYLIST_COUNT": "{count} songs",
    "RJ_PLAYLIST_NO_SONGS": "No songs here.",
    # typed search (U3)
    "RJ_SEARCH_TITLE": "🔎 <b>Search RadioJavan</b>",
    "RJ_SEARCH_PROMPT": "Send a song, artist, or playlist name.",
    "RJ_SEARCH_CANCEL_HINT": "Tap ✖ Cancel to stop searching.",
    "RJ_SEARCH_TOO_LONG": "That search is too long.",
    "RJ_SEARCH_CANCELLED": "Search stopped.",
    "RJ_SEARCH_RESULTS_HEAD": (
        "🔎 <b>Results for “{query}”</b> · page {page}/{pages}"
    ),
    "RJ_SEARCH_SONGS": "<b>Songs</b>",
    "RJ_SEARCH_ARTISTS": "<b>Artists</b>",
    "RJ_SEARCH_PLAYLISTS": "<b>Playlists</b>",
    "RJ_SEARCH_ARTIST_LINE": "🎤 {name}",
    "RJ_SEARCH_PLAYLIST_LINE": "🎼 {title}",
    "RJ_SEARCH_NO_MATCHES": "No matches for “{query}”.",
    # button labels
    "RJ_BTN_FEATURED": "⭐ Featured",
    "RJ_BTN_TRENDING": "🔥 Trending",
    "RJ_BTN_POPULAR": "🎵 Popular",
    "RJ_BTN_SEARCH": "🔎 Search",
    "RJ_BTN_MENU": "◀ Menu",
    "RJ_BTN_MORE": "More ▶",
    "RJ_BTN_BACK": "◀ Back",
    "RJ_BTN_RETRY": "🔁 Try again",
    "RJ_BTN_PLAY": "▶ {n}",
    "RJ_BTN_DETAIL_OPEN": "⋯ {n}",
    "RJ_BTN_PLAY_SONG": "▶ Play",
    "RJ_BTN_SAVE": "💾 Save",
    "RJ_BTN_SAVING": "⏳ Saving…",
    "RJ_BTN_ARTIST": "🎤 Artist",
    "RJ_BTN_DETAIL_BACK": "↩ Back",
    "RJ_BTN_ENTITY_MENU": "☰ Menu",
    "RJ_BTN_SEARCH_CANCEL": "✖ Cancel",
    "RJ_BTN_SEARCH_NEW": "🔎 New search",
    # toasts (private / stale / bad-page / busy)
    "TOAST_RJ_PRIVATE": "RadioJavan is available in private chat only.",
    "TOAST_RJ_STALE": (
        "This card has expired. Open /radiojavan and try again."
    ),
    "TOAST_RJ_BAD_PAGE": "Bad page.",
    "TOAST_RJ_BUSY": "One song at a time — wait for this one to finish.",
}


def test_every_chat_copy_key_is_pinned():
    for name, expected in CHAT_COPY.items():
        assert getattr(copy, name) == expected, name
    pinned = set(CHAT_COPY)
    shipped = {name for name in dir(copy)
               if name.startswith("RJ_") or name.startswith("TOAST_RJ_")}
    assert shipped == pinned, f"unpinned chat copy: {shipped - pinned}"


def test_the_radiojavan_task_label_is_pinned():
    from utils.tasks import TASK_LABELS

    assert TASK_LABELS["radiojavan"] == "Delivering"


async def test_home_keyboard_carries_the_catalog_entry_and_opens_it(rj_user):
    """The Home keyboard is the catalog's entry point: one `rj:menu` row,
    and the tapped card becomes the catalog menu in place."""
    assert copy.BTN_RADIOJAVAN == "🎧 RadioJavan"
    assert "rj:menu" in _callbacks(keyboards.home_keyboard)

    bot = make_bot()
    context = make_context(_FeedApi(None, []), bot)
    update = make_callback("rj:menu", user_id=rj_user)

    await radiojavan.on_rj_menu(update, context)

    text, markup = _last_edit(bot)
    assert text == copy.RJ_MENU_BODY
    assert any(cb == "rj:search" for cb in _callbacks(markup))
    assert any(cb.startswith("rj:feed:") for cb in _callbacks(markup))

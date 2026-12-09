"""`/radiojavan` — the chat catalog: menu, feeds and Play (cycle 002 U1).

A private chat opens one menu card (three feeds, Search, and Open in app
only when `MINIAPP_URL` is set); a group gets one line and no keyboard
(R1). A feed fetches one upstream page (20 items) and renders it five
songs at a time: `[▶ n]` per row, a local pager, and **More** on the last
local page to fetch the next upstream page (R2). `▶ n` delivers the song
as a Telegram audio message carrying the list's keyboard and creates no
library row (R3).

Every card reuses the library machinery (R11): plain text edited in
place with a fresh-message fallback, 8-hex tokens in the `rj_pages` store
(300 s TTL) carrying `tg_id`, `page` and `page_size`, private-chat and
owner checks, and a stale/foreign/out-of-range tap that toasts and runs
nothing (R7). Play runs as one registered `radiojavan` task with an
awaitable worker; a per-user busy entry covers Play and later Save (R12).
"""
import asyncio
import math
import re
from logging import getLogger

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from configurations import settings
from utils import copy, keyboards
from utils.ack import answer_callback
from utils.constants.keyboards import (
    RJ_FEED_CALLBACK_PATTERN,
    RJ_MORE_CALLBACK_PATTERN,
    RJ_PAGE_CALLBACK_PATTERN,
    RJ_ROW_CALLBACK_PATTERN,
)
from utils.custom_context import MyContext
from utils.helpers import escape_html
from utils.tasks import DONE, FAILED, get_registry
from utils.tokens import get_token_store
from web.rj_client import RJ_MAX_PAGE, RjError
from web.rj_save import deliver_rj_song

# Init logger
logger = getLogger(__name__)

# bot_data store for frozen feed pages (plan 002 §6 U1):
#   {"kind": "feed", "feed": str, "upstream_page": int, "items": [item],
#    "page": int, "page_size": 5, "tg_id": int}
RJ_STORE = "rj_pages"
RJ_TTL_SECONDS = 300
RJ_PAGE_SIZE = 5
# Per-user busy entry in bot_data; Play and later Save share it (R12).
RJ_BUSY_KEY = "rj_busy"

_FEED_TITLES = {
    "featured": copy.RJ_FEED_FEATURED,
    "trending": copy.RJ_FEED_TRENDING,
    "popular": copy.RJ_FEED_POPULAR,
}


# --- shared guards / rendering primitives --------------------------------------

def _button_url() -> str:
    """The Web App URL, or "" when the Mini App is not configured."""
    base = (settings.MINIAPP_URL or "").rstrip("/")
    return base + "/radiojavan" if base else ""


def _private_ok(update: Update) -> bool:
    """RJ cards are private by construction: group taps get one toast,
    nothing renders and no catalog data is exposed (plan §4.2)."""
    chat = update.effective_chat
    return chat is not None and chat.type == "private"


def _message_is_card(message) -> bool:
    """True when the clicked message can be edited into another card.

    A delivered audio (the Play keyboard rides it) never gets edited —
    editing would clobber the user's file.
    """
    if message is None:
        return False
    for media in ("audio", "video", "document", "animation", "voice",
                  "video_note"):
        if getattr(message, media, None):
            return False
    return True


async def _show_text(update: Update, context: MyContext, text: str,
                     markup, *, edit: bool,
                     edit_message_id: int | None = None) -> int | None:
    """Render one text card: in-place edit of the clicked (or named)
    message when it allows it, otherwise a fresh message. A failed edit
    degrades to a fresh message (the library's contract)."""
    cq = update.callback_query
    target_id = edit_message_id
    if target_id is None and edit and cq is not None:
        target_id = (cq.message.message_id
                     if _message_is_card(cq.message) else None)
    if target_id is not None:
        chat_id = (cq.message.chat_id if cq is not None
                   else update.effective_chat.id)
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                text=text,
                parse_mode=ParseMode.HTML,
                message_id=target_id,
                reply_markup=markup,
            )
            return target_id
        except TelegramError:
            logger.warning("RJ card could not be edited; sending a new card",
                           exc_info=True)
    chat_id = (
        cq.message.chat_id
        if cq is not None and cq.message is not None
        else update.effective_chat.id
    )
    message = await context.bot.send_message(
        chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    return getattr(message, "message_id", None)


# --- feed snapshots ------------------------------------------------------------

def _local_pages(items: list, page_size: int = RJ_PAGE_SIZE) -> int:
    """At least one page: an empty upstream feed still renders the empty
    card rather than a zero-page pager."""
    return max(1, math.ceil(len(items) / page_size))


def _put_feed_snapshot(context: MyContext, tg_id: int, feed: str,
                       upstream_page: int, items: list, page: int) -> str:
    """Register one frozen feed render; the token names exactly this
    local page for 300 s (later requests never shift what a card
    points at — stale -> toast, never a wrong song)."""
    return get_token_store(context, RJ_STORE).put(
        {"kind": "feed", "feed": feed, "upstream_page": upstream_page,
         "items": items, "page": page, "page_size": RJ_PAGE_SIZE,
         "tg_id": tg_id},
        RJ_TTL_SECONDS,
    )


def _feed_entry(context: MyContext, token: str, tg_id: int) -> dict | None:
    """The owner-checked feed snapshot, or None for a stale/foreign
    token (both answer the same toast, running nothing)."""
    entry = get_token_store(context, RJ_STORE).get(token)
    if (entry is None or entry.get("kind") != "feed"
            or entry.get("tg_id") != tg_id):
        return None
    return entry


# --- card rendering ------------------------------------------------------------

def _feed_text(entry: dict, page_items: list, start: int) -> str:
    """The feed body: heading + five numbered songs. Every catalog
    string is escaped; no media URL or path reaches the text (R7)."""
    pages = _local_pages(entry["items"], entry["page_size"])
    head = copy.RJ_FEED_HEAD.format(
        title=_FEED_TITLES[entry["feed"]], page=entry["page"], pages=pages)
    lines = []
    for offset, item in enumerate(page_items):
        n = start + offset + 1
        title = escape_html(item.get("title") or "")
        artist = escape_html(item.get("artist") or "")
        if artist:
            lines.append(copy.RJ_TRACK_LINE_ARTIST.format(
                n=n, title=title, artist=artist))
        else:
            lines.append(copy.RJ_TRACK_LINE.format(n=n, title=title))
    return head + "\n\n" + "\n".join(lines)


async def _render_menu(update: Update, context: MyContext, *, edit: bool,
                       edit_message_id: int | None = None) -> None:
    """The menu card (R1). Open in app exists only with `MINIAPP_URL`."""
    await _show_text(update, context, copy.RJ_MENU_BODY,
                     keyboards.rj_menu_keyboard(_button_url()),
                     edit=edit, edit_message_id=edit_message_id)


async def _render_feed_snapshot(update: Update, context: MyContext,
                                token: str, entry: dict, *,
                                edit: bool) -> None:
    """Render one local page from a frozen snapshot (no upstream call)."""
    size = entry["page_size"]
    page = entry["page"]
    items = entry["items"]
    start = (page - 1) * size
    page_items = items[start:start + size]
    pages = _local_pages(items, size)
    more_available = (page == pages
                      and entry["upstream_page"] < RJ_MAX_PAGE)
    await _show_text(
        update, context,
        _feed_text(entry, page_items, start),
        keyboards.rj_feed_keyboard(
            token, page=page, pages=pages, count=len(page_items),
            more_available=more_available),
        edit=edit,
    )


async def _load_upstream_feed(update: Update, context: MyContext,
                              feed: str, upstream_page: int) -> list | None:
    """Fetch one upstream page; a failure edits the honest error card
    (Retry the same page / Menu) and returns None."""
    try:
        data = await context.rj.browse(feed, upstream_page)
    except RjError as exc:
        await _show_text(update, context, exc.message,
                         keyboards.rj_error_keyboard(feed, upstream_page),
                         edit=True)
        return None
    return data["items"]


# --- command entry -------------------------------------------------------------

async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/radiojavan: the menu in a private chat, one line in a group."""
    chat = update.effective_chat
    if chat is None:
        return None
    if chat.type != "private":
        await context.bot.send_message(
            chat_id=chat.id, text=copy.RJ_GROUP_LINE,
            parse_mode=ParseMode.HTML, reply_markup=None)
        return None
    await context.bot.send_message(
        chat_id=chat.id,
        text=copy.RJ_MENU_BODY,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboards.rj_menu_keyboard(_button_url()),
    )
    return None


# --- callback handlers (wired in bot/handlers/callbacks.py) --------------------

async def on_rj_menu(update: Update, context: MyContext):
    """`rj:menu` — edit the clicked card back into the menu."""
    cq = update.callback_query
    assert cq is not None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    await answer_callback(cq)
    await _render_menu(update, context, edit=True)


async def on_rj_feed(update: Update, context: MyContext):
    """`rj:feed:<feed>:<page>` — fetch one upstream page and render its
    page 1. The page is validated 1..RJ_MAX_PAGE before any call (R7)."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_FEED_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    feed, page = match.group(1), int(match.group(2))
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    if not 1 <= page <= RJ_MAX_PAGE:
        await answer_callback(cq, copy.TOAST_RJ_BAD_PAGE)
        return
    await answer_callback(cq)
    items = await _load_upstream_feed(update, context, feed, page)
    if items is None:
        return
    if not items:
        await _show_text(update, context, copy.RJ_NO_MORE,
                         keyboards.rj_no_more_keyboard(feed), edit=True)
        return
    tg_id = update.effective_user.id
    token = _put_feed_snapshot(context, tg_id, feed, page, items, 1)
    entry = get_token_store(context, RJ_STORE).get(token)
    await _render_feed_snapshot(update, context, token, entry, edit=True)


async def on_rj_page(update: Update, context: MyContext):
    """`rj:page:<token>:<n>` — re-render local page n from the frozen
    snapshot (no upstream call). Out-of-range/stale/foreign toasts and
    renders nothing."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_PAGE_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token, page = match.group(1), int(match.group(2))
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _feed_entry(context, token, update.effective_user.id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    if not 1 <= page <= _local_pages(entry["items"], entry["page_size"]):
        await answer_callback(cq, copy.TOAST_RJ_BAD_PAGE)
        return
    await answer_callback(cq)
    next_token = _put_feed_snapshot(
        context, entry["tg_id"], entry["feed"], entry["upstream_page"],
        entry["items"], page)
    next_entry = get_token_store(context, RJ_STORE).get(next_token)
    await _render_feed_snapshot(update, context, next_token, next_entry,
                                edit=True)


async def on_rj_more(update: Update, context: MyContext):
    """`rj:more:<token>` — fetch the next upstream page for the same
    feed and render its page 1. An empty page edits to the "No more
    songs" card with Back/Menu."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_MORE_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token = match.group(1)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _feed_entry(context, token, update.effective_user.id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    feed = entry["feed"]
    next_page = entry["upstream_page"] + 1
    await answer_callback(cq)
    if next_page > RJ_MAX_PAGE:
        await _show_text(update, context, copy.RJ_NO_MORE,
                         keyboards.rj_no_more_keyboard(feed), edit=True)
        return
    items = await _load_upstream_feed(update, context, feed, next_page)
    if items is None:
        return
    if not items:
        await _show_text(update, context, copy.RJ_NO_MORE,
                         keyboards.rj_no_more_keyboard(feed), edit=True)
        return
    new_token = _put_feed_snapshot(context, entry["tg_id"], feed,
                                   next_page, items, 1)
    new_entry = get_token_store(context, RJ_STORE).get(new_token)
    await _render_feed_snapshot(update, context, new_token, new_entry,
                                edit=True)


async def _play_worker(context: MyContext, task, tg_id: int, item: dict,
                       markup) -> None:
    """The awaitable Play task: deliver the audio (no row), then finish
    the task honestly and clear the per-user busy entry."""
    registry = get_registry(context)
    try:
        result = await deliver_rj_song(
            context.bot, tg_id, item["id"], api=context.rj, save=False,
            reply_markup=markup)
        if result["state"] == "done":
            registry.finish(task.token, DONE, note="sent")
        else:
            registry.finish(task.token, FAILED,
                           note=result.get("error") or copy.RJ_SEND_FAILED)
    except Exception:
        logger.exception("RJ play worker failed")
        registry.finish(task.token, FAILED, note=copy.RJ_SEND_FAILED)
    finally:
        busy = context.application.bot_data.get(RJ_BUSY_KEY)
        if busy is not None:
            busy.discard(tg_id)


async def on_rj_row(update: Update, context: MyContext):
    """`rj:row:<token>:<i>` — Play row i of the rendered local page.

    Answers first, then starts one `radiojavan` task; the handler returns
    before delivery finishes (R12). A second tap while this user's
    delivery runs gets the busy toast and creates no task.
    """
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_ROW_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token, index_s = match.group(1), match.group(2)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    tg_id = update.effective_user.id
    entry = _feed_entry(context, token, tg_id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    size = entry["page_size"]
    start = (entry["page"] - 1) * size
    index = int(index_s)
    page_items = entry["items"][start:start + size]
    # i is the position on the RENDERED page (R2): an index past the
    # rows this card prints is stale, never a hidden item.
    if not 1 <= index <= len(page_items):
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    item = page_items[index - 1]

    bot_data = context.application.bot_data
    busy = bot_data.setdefault(RJ_BUSY_KEY, set())
    if tg_id in busy:
        await answer_callback(cq, copy.TOAST_RJ_BUSY)
        return
    busy.add(tg_id)
    await answer_callback(cq)

    registry = get_registry(context)
    task = registry.create(
        owner_user_id=tg_id, chat_id=tg_id, kind="radiojavan",
        input=item["id"],
        # /tasks renders HTML: catalog strings are upstream data and are
        # escaped once, at storage (§4.2), never interpolated raw.
        title=escape_html(item.get("title") or item["id"]),
        # a delivery cannot be stopped mid-upload; no dead Cancel key.
        cancellable=False)
    pages = _local_pages(entry["items"], size)
    markup = keyboards.rj_feed_keyboard(
        token, page=entry["page"], pages=pages, count=len(page_items),
        more_available=(entry["page"] == pages
                        and entry["upstream_page"] < RJ_MAX_PAGE))
    worker = asyncio.create_task(
        _play_worker(context, task, tg_id, item, markup))
    registry.attach(task.token, worker)

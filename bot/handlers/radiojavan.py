"""`/radiojavan` — the chat catalog (cycle 002 U1/U2).

A private chat opens one menu card (three feeds, Search, and Open in app
only when `MINIAPP_URL` is set); a group gets one line and no keyboard
(R1). A feed fetches one upstream page (20 items) and renders it five
songs at a time: `[▶ n] [⋯ n]` per row, a local pager, and **More** on
the last local page to fetch the next upstream page (R2). `▶ n`
delivers the song as a Telegram audio message carrying the list's
keyboard and creates no library row (R3). `⋯ n` opens the song card
(U2): Play, Save, Artist (when named), Open in app (when configured),
and Back to the list **on its page** (R4). Save delivers the audio,
records the `rj:<id>` row and flips the card to Saved.

Every card reuses the library machinery (R11): plain text edited in
place with a fresh-message fallback, 8-hex tokens in the `rj_pages` store
(300 s TTL) carrying `tg_id`, `page` and `page_size`, private-chat and
owner checks, and a stale/foreign/out-of-range tap that toasts and runs
nothing (R7). Play and Save run as one registered `radiojavan` task each
with an awaitable worker; a per-user busy entry covers both (R12).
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
    RJ_ARTIST_CALLBACK_PATTERN,
    RJ_DETAIL_CALLBACK_PATTERN,
    RJ_DETAIL_OPEN_CALLBACK_PATTERN,
    RJ_FEED_CALLBACK_PATTERN,
    RJ_MORE_CALLBACK_PATTERN,
    RJ_PAGE_CALLBACK_PATTERN,
    RJ_PLAYLIST_CALLBACK_PATTERN,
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

# bot_data store for frozen card pages (plan 002 §6 U1/U2):
#   feed:     {"kind": "feed", "feed": str, "upstream_page": int,
#              "items": [item], "page": int, "page_size": 5, "tg_id": int}
#   detail:   {"kind": "detail", "item": dict, "tg_id": int,
#              "back": {"token": str, "page": int} | None,
#              "feed": str | None}          (feed = the origin feed name)
#   artist:   {"kind": "artist", "name": str, "title": str, "items": [item],
#              "page": int, "page_size": 5, "followers": int | None,
#              "tg_id": int, "back": {...} | None}
#   playlist: {"kind": "playlist", "playlist_id": str, "title": str,
#              "owner": str | None, "count": int | None, "items": [item],
#              "page": int, "page_size": 5, "tg_id": int, "back": {...}}
RJ_STORE = "rj_pages"
RJ_TTL_SECONDS = 300
RJ_PAGE_SIZE = 5
# Per-user busy entry in bot_data; Play and Save share it (R12).
RJ_BUSY_KEY = "rj_busy"
# Snapshot kinds that render numbered song rows and page locally.
RJ_LIST_KINDS = frozenset({"feed", "artist", "playlist"})
# Snapshot kinds that carry a `back` origin (the escape path).
RJ_BACK_KINDS = frozenset({"detail", "artist", "playlist"})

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


async def _edit_card(context: MyContext, chat_id: int, message_id: int | None,
                     text: str, markup) -> None:
    """Edit the captured card after a delivery; a deleted card degrades
    to a fresh message (never a silent miss, never an edit over audio —
    the captured id always names the text card)."""
    if message_id is not None:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
                message_id=message_id, reply_markup=markup)
            return
        except TelegramError:
            logger.warning("RJ card could not be edited after delivery",
                           exc_info=True)
    await context.bot.send_message(
        chat_id=chat_id, text=text, parse_mode=ParseMode.HTML,
        reply_markup=markup)


# --- per-user busy gate (R12) ---------------------------------------------------

def _busy_set(context: MyContext) -> set:
    return context.application.bot_data.setdefault(RJ_BUSY_KEY, set())


def _claim_busy(context: MyContext, tg_id: int) -> bool:
    """False when a Play/Save for this user is already running."""
    busy = _busy_set(context)
    if tg_id in busy:
        return False
    busy.add(tg_id)
    return True


def _release_busy(context: MyContext, tg_id: int) -> None:
    _busy_set(context).discard(tg_id)


# --- snapshots ------------------------------------------------------------------

def _local_pages(items: list, page_size: int = RJ_PAGE_SIZE) -> int:
    """At least one page: an empty upstream feed still renders the empty
    card rather than a zero-page pager."""
    return max(1, math.ceil(len(items) / page_size))


def _page_items(entry: dict) -> list:
    """The rows of the entry's rendered local page."""
    size = entry.get("page_size") or RJ_PAGE_SIZE
    start = (int(entry.get("page") or 1) - 1) * size
    return (entry.get("items") or [])[start:start + size]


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


def _put_detail_snapshot(context: MyContext, tg_id: int, item: dict,
                         back: dict | None, feed: str | None = None) -> str:
    """Register one frozen song card. `back` names the list page (or the
    artist card) it was opened from; `feed` is the origin feed name, so
    Back survives an expired origin by rendering that feed's page 1."""
    return get_token_store(context, RJ_STORE).put(
        {"kind": "detail", "item": item, "tg_id": tg_id,
         "back": back, "feed": feed},
        RJ_TTL_SECONDS,
    )


def _put_artist_snapshot(context: MyContext, tg_id: int, *, name: str,
                         title: str, items: list, page: int,
                         back: dict | None,
                         followers: int | None = None) -> str:
    return get_token_store(context, RJ_STORE).put(
        {"kind": "artist", "name": name, "title": title, "items": items,
         "page": page, "page_size": RJ_PAGE_SIZE, "followers": followers,
         "tg_id": tg_id, "back": back},
        RJ_TTL_SECONDS,
    )


def _put_playlist_snapshot(context: MyContext, tg_id: int, *,
                           playlist_id: str, title: str, owner: str | None,
                           count: int | None, items: list, page: int,
                           back: dict | None) -> str:
    return get_token_store(context, RJ_STORE).put(
        {"kind": "playlist", "playlist_id": playlist_id, "title": title,
         "owner": owner, "count": count, "items": items, "page": page,
         "page_size": RJ_PAGE_SIZE, "tg_id": tg_id, "back": back},
        RJ_TTL_SECONDS,
    )


def _entry(context: MyContext, token: str, tg_id: int,
           kinds) -> dict | None:
    """The owner- and kind-checked snapshot, or None for a
    stale/foreign token (both answer the same toast, running nothing)."""
    entry = get_token_store(context, RJ_STORE).get(token)
    if (entry is None or entry.get("kind") not in kinds
            or entry.get("tg_id") != tg_id):
        return None
    return entry


def _feed_entry(context: MyContext, token: str, tg_id: int) -> dict | None:
    return _entry(context, token, tg_id, {"feed"})


def _list_entry(context: MyContext, token: str, tg_id: int) -> dict | None:
    return _entry(context, token, tg_id, RJ_LIST_KINDS)


# --- card rendering ------------------------------------------------------------

def _duration_label(value) -> str:
    """Seconds -> m:ss; a missing/zero duration omits the component."""
    try:
        total = int(round(float(value)))
    except (TypeError, ValueError):
        return ""
    if total <= 0:
        return ""
    return f"{total // 60}:{total % 60:02d}"


def _track_rows(page_items: list, start: int) -> str:
    """The shared numbered rows. Every catalog string is escaped; no
    media URL or path reaches the text (R7)."""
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
    return "\n".join(lines)


def _feed_text(entry: dict, page_items: list, start: int) -> str:
    """The feed body: heading + five numbered songs."""
    pages = _local_pages(entry["items"], entry["page_size"])
    head = copy.RJ_FEED_HEAD.format(
        title=_FEED_TITLES[entry["feed"]], page=entry["page"], pages=pages)
    return head + "\n\n" + _track_rows(page_items, start)


def _artist_text(entry: dict, page_items: list, start: int) -> str:
    """Artist hero line (name + follower line when known) + songs."""
    head = [copy.RJ_ARTIST_HEAD.format(
        name=escape_html(entry.get("name") or entry.get("title") or ""))]
    followers = entry.get("followers")
    if isinstance(followers, int) and followers > 0:
        head.append(copy.RJ_ARTIST_FOLLOWERS.format(count=f"{followers:,}"))
    rows = _track_rows(page_items, start)
    if rows:
        return "\n".join(head) + "\n\n" + rows
    return "\n".join(head) + "\n\n" + copy.RJ_ARTIST_NO_SONGS


def _playlist_text(entry: dict, page_items: list, start: int) -> str:
    """Playlist title, owner/count when known, ordered songs."""
    title = escape_html(entry.get("title") or "")
    head = [copy.RJ_PLAYLIST_HEAD.format(title=title)]
    owner = (entry.get("owner") or "").strip()
    count = entry.get("count")
    if owner and count:
        head.append(copy.RJ_PLAYLIST_META.format(
            owner=escape_html(owner), count=count))
    elif owner:
        head.append(escape_html(owner))
    rows = _track_rows(page_items, start)
    if rows:
        return "\n".join(head) + "\n\n" + rows
    return "\n".join(head) + "\n\n" + copy.RJ_PLAYLIST_NO_SONGS


def _detail_text(entry: dict, *, saving: bool = False, saved: bool = False,
                 error: str | None = None) -> str:
    """The song card body: title, artist, album, duration, source badge,
    then one honest state line. Catalog strings are escaped."""
    item = entry["item"]
    lines = [copy.RJ_DETAIL_HEAD.format(
        title=escape_html(item.get("title") or ""))]
    artist = escape_html(item.get("artist") or "")
    if artist:
        lines.append(copy.RJ_DETAIL_ARTIST.format(artist=artist))
    meta = []
    album = escape_html(item.get("album") or "")
    if album:
        meta.append(copy.RJ_DETAIL_ALBUM.format(album=album))
    duration = _duration_label(item.get("duration_sec"))
    if duration:
        meta.append(copy.RJ_DETAIL_DURATION.format(duration=duration))
    if meta:
        lines.append(" · ".join(meta))
    lines.append(copy.RJ_DETAIL_SOURCE)
    if saving:
        lines.append(copy.RJ_DETAIL_SAVING)
    elif saved:
        lines.append(copy.RJ_DETAIL_SAVED)
    elif error:
        lines.append(copy.RJ_DETAIL_SAVE_FAILED.format(
            error=escape_html(error)))
    return "\n".join(lines)


def _list_markup(token: str, entry: dict) -> keyboards.InlineKeyboardMarkup:
    """The snapshot's own keyboard, attached to a delivered audio so the
    actions keep working from the message too."""
    size = entry.get("page_size") or RJ_PAGE_SIZE
    items = entry.get("items") or []
    pages = _local_pages(items, size)
    page = entry.get("page") or 1
    count = len(_page_items(entry))
    if entry.get("kind") == "feed":
        return keyboards.rj_feed_keyboard(
            token, page=page, pages=pages, count=count,
            more_available=(page >= pages
                            and entry["upstream_page"] < RJ_MAX_PAGE))
    return keyboards.rj_entity_keyboard(
        token, page=page, pages=pages, count=count)


def _mint_artist_token(context: MyContext, tg_id: int, item: dict,
                       detail_token: str) -> str | None:
    """U2 mints the Artist key's token from `item["artist"]`; the card
    fetches its songs when opened (no dead key, no upstream call while
    rendering the song card)."""
    name = (item.get("artist") or "").strip()
    if not name:
        return None
    return _put_artist_snapshot(
        context, tg_id, name=name, title=name, items=[], page=1,
        back={"token": detail_token, "page": 1})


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


async def _render_entity_page(update: Update, context: MyContext,
                              entry: dict, page: int, *, edit: bool) -> None:
    """One artist/playlist page from the (in-memory) snapshot; mints the
    token the rendered rows point at, so two cards can coexist. U4 adds
    `sub` copy and the results origin through the same path."""
    size = entry.get("page_size") or RJ_PAGE_SIZE
    items = entry.get("items") or []
    pages = _local_pages(items, size)
    page = min(max(1, int(page)), pages)
    start = (page - 1) * size
    page_items = items[start:start + size]
    if entry.get("kind") == "artist":
        token = _put_artist_snapshot(
            context, entry["tg_id"], name=entry.get("name") or "",
            title=entry.get("title") or entry.get("name") or "",
            items=items, page=page, back=entry.get("back"),
            followers=entry.get("followers"))
        text = _artist_text(entry, page_items, start)
    else:
        token = _put_playlist_snapshot(
            context, entry["tg_id"],
            playlist_id=entry.get("playlist_id") or "",
            title=entry.get("title") or "", owner=entry.get("owner"),
            count=entry.get("count"), items=items, page=page,
            back=entry.get("back"))
        text = _playlist_text(entry, page_items, start)
    await _show_text(
        update, context, text,
        keyboards.rj_entity_keyboard(
            token, page=page, pages=pages, count=len(page_items)),
        edit=edit,
    )


async def _render_list_page(update: Update, context: MyContext,
                            token: str, entry: dict, page: int, *,
                            edit: bool) -> None:
    """Re-render one local page of any list snapshot (feed/artist/
    playlist), clamped to the pages the freeze actually has."""
    size = entry.get("page_size") or RJ_PAGE_SIZE
    pages = _local_pages(entry.get("items") or [], size)
    page = min(max(1, int(page)), pages)
    if entry.get("kind") == "feed":
        next_token = _put_feed_snapshot(
            context, entry["tg_id"], entry["feed"],
            entry["upstream_page"], entry["items"], page)
        next_entry = get_token_store(context, RJ_STORE).get(next_token)
        await _render_feed_snapshot(update, context, next_token, next_entry,
                                    edit=edit)
        return
    await _render_entity_page(update, context, entry, page, edit=edit)


async def _render_detail(update: Update, context: MyContext, token: str,
                         entry: dict, *, edit: bool) -> None:
    """The song card for a frozen detail snapshot."""
    await _show_text(update, context, _detail_text(entry),
                     _detail_markup(context, token, entry), edit=edit)


def _detail_markup(context: MyContext, token: str, entry: dict, *,
                   saving: bool = False, saved: bool = False,
                   artist_token: str | None = None):
    """The song card's keyboard; the caller may mint the Artist token
    once and reuse it across the Saving/Saved states."""
    if artist_token is None:
        artist_token = _mint_artist_token(context, entry["tg_id"],
                                          entry["item"], token)
    return keyboards.rj_detail_keyboard(
        token, artist_token=artist_token, web_app_url=_button_url(),
        saving=saving, saved=saved)


async def _render_origin_fallback(update: Update, context: MyContext,
                                  entry: dict, *, edit: bool) -> None:
    """The Back origin expired or is gone: render the detail's own feed
    page 1 when the card knows its feed, otherwise the menu — never a
    guessed list."""
    feed = entry.get("feed")
    if feed in _FEED_TITLES:
        items = await _load_upstream_feed(update, context, feed, 1)
        if items is None:
            return
        if not items:
            await _show_text(update, context, copy.RJ_NO_MORE,
                             keyboards.rj_no_more_keyboard(feed), edit=edit)
            return
        token = _put_feed_snapshot(context, entry["tg_id"], feed, 1,
                                   items, 1)
        next_entry = get_token_store(context, RJ_STORE).get(token)
        await _render_feed_snapshot(update, context, token, next_entry,
                                    edit=edit)
        return
    await _render_menu(update, context, edit=edit)


async def _render_back(update: Update, context: MyContext, entry: dict, *,
                       edit: bool) -> None:
    """Back to the snapshot named by `back`, on its page, from the
    frozen store (no upstream call)."""
    back = entry.get("back") or {}
    target_token = back.get("token")
    target = get_token_store(context, RJ_STORE).get(target_token)
    if (target is None or target.get("tg_id") != entry.get("tg_id")):
        await _render_origin_fallback(update, context, entry, edit=edit)
        return
    page = int(back.get("page") or target.get("page") or 1)
    if target.get("kind") in RJ_LIST_KINDS:
        await _render_list_page(update, context, target_token, target, page,
                                edit=edit)
        return
    if target.get("kind") == "detail":
        await _render_detail(update, context, target_token, target,
                             edit=edit)
        return
    await _render_origin_fallback(update, context, entry, edit=edit)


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
    """`rj:page:<token>:<n>` — re-render local page n from a frozen list
    snapshot (feed, artist or playlist; no upstream call).
    Out-of-range/stale/foreign toasts and renders nothing."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_PAGE_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token, page = match.group(1), int(match.group(2))
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _list_entry(context, token, update.effective_user.id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    size = entry.get("page_size") or RJ_PAGE_SIZE
    if not 1 <= page <= _local_pages(entry.get("items") or [], size):
        await answer_callback(cq, copy.TOAST_RJ_BAD_PAGE)
        return
    await answer_callback(cq)
    await _render_list_page(update, context, token, entry, page, edit=True)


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


# --- detail card (U2) -----------------------------------------------------------

def _task_title(item: dict) -> str:
    # /tasks renders HTML: catalog strings are upstream data and are
    # escaped once, at storage (§4.2), never interpolated raw.
    return escape_html(item.get("title") or item["id"])


async def on_rj_detail_open(update: Update, context: MyContext):
    """`rj:d:<token>:<i>` — open the song card for row i of the rendered
    local page. The detail snapshot carries the origin list + page so
    Back restores exactly that page (R4)."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_DETAIL_OPEN_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token, index_s = match.group(1), match.group(2)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    tg_id = update.effective_user.id
    entry = _list_entry(context, token, tg_id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    page_items = _page_items(entry)
    index = int(index_s)
    if not 1 <= index <= len(page_items):
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    item = page_items[index - 1]
    await answer_callback(cq)
    detail_token = _put_detail_snapshot(
        context, tg_id, item,
        {"token": token, "page": entry.get("page") or 1},
        feed=entry.get("feed"))
    detail_entry = get_token_store(context, RJ_STORE).get(detail_token)
    await _render_detail(update, context, detail_token, detail_entry,
                         edit=True)


async def _play_song(update: Update, context: MyContext, token: str,
                     entry: dict) -> None:
    """Play from the song card: the same task path as a list row."""
    cq = update.callback_query
    tg_id = update.effective_user.id
    if not _claim_busy(context, tg_id):
        await answer_callback(cq, copy.TOAST_RJ_BUSY)
        return
    await answer_callback(cq)
    item = entry["item"]
    markup = _detail_markup(context, token, entry)
    registry = get_registry(context)
    task = registry.create(
        owner_user_id=tg_id, chat_id=tg_id, kind="radiojavan",
        input=item["id"], title=_task_title(item),
        # a delivery cannot be stopped mid-upload; no dead Cancel key.
        cancellable=False)
    worker = asyncio.create_task(
        _play_worker(context, task, tg_id, item, markup))
    registry.attach(task.token, worker)


async def _save_song(update: Update, context: MyContext, token: str,
                     entry: dict) -> None:
    """Save from the song card: busy-gate, flip the card to Saving…,
    then one task delivers the audio + row and edits the SAME card to
    Saved (or an honest inline error)."""
    cq = update.callback_query
    tg_id = update.effective_user.id
    if not _claim_busy(context, tg_id):
        await answer_callback(cq, copy.TOAST_RJ_BUSY)
        return
    try:
        await answer_callback(cq)
        item = entry["item"]
        artist_token = _mint_artist_token(context, tg_id, item, token)
        # Never edit a delivered audio: the Saving card is captured here
        # and the worker edits THAT message, whatever message was tapped.
        card_id = await _show_text(
            update, context, _detail_text(entry, saving=True),
            _detail_markup(context, token, entry, artist_token=artist_token,
                           saving=True),
            edit=True)
        chat_id = (cq.message.chat_id if cq.message is not None
                   else update.effective_chat.id)
        saved_markup = _detail_markup(context, token, entry,
                                      artist_token=artist_token, saved=True)
        registry = get_registry(context)
        task = registry.create(
            owner_user_id=tg_id, chat_id=tg_id, kind="radiojavan",
            input=item["id"], title=_task_title(item), cancellable=False)
        worker = asyncio.create_task(
            _save_worker(context, task, tg_id, chat_id, card_id, token, entry,
                         saved_markup))
        registry.attach(task.token, worker)
    except Exception:
        # nothing was started, so nothing else can release the busy key
        _release_busy(context, tg_id)
        raise


async def _save_worker(context: MyContext, task, tg_id: int, chat_id: int,
                       card_id: int | None, token: str, entry: dict,
                       saved_markup) -> None:
    """The awaitable Save task: one delivery (audio + row), then edit the
    captured card to Saved or an honest inline error; clear busy."""
    registry = get_registry(context)
    item = entry["item"]
    try:
        result = await deliver_rj_song(
            context.bot, tg_id, item["id"], api=context.rj, save=True,
            reply_markup=saved_markup)
    except Exception:  # deliver_rj_song never raises, but nothing is lost
        logger.exception("RJ save worker failed")
        result = {"state": "error", "error": copy.RJ_SEND_FAILED}

    try:
        if result["state"] == "done":
            # The audio + row are already delivered: a card-render
            # failure must never rewrite the task as failed (or leak a
            # second row into the recent list via a second finish()).
            try:
                await _edit_card(context, chat_id, card_id,
                                 _detail_text(entry, saved=True),
                                 saved_markup)
            except Exception:
                logger.warning("could not render the RJ saved card",
                               exc_info=True)
            registry.finish(task.token, DONE, note="saved")
        else:
            error = result.get("error") or copy.RJ_SEND_FAILED
            try:
                await _edit_card(
                    context, chat_id, card_id,
                    _detail_text(entry, error=error),
                    _detail_markup(context, token, entry))
            except Exception:
                logger.warning("could not render the RJ save error card",
                               exc_info=True)
            registry.finish(task.token, FAILED, note=error)
    finally:
        _release_busy(context, tg_id)


async def on_rj_detail(update: Update, context: MyContext):
    """`rj:<play|save|back>:<token>` — the song card's actions. The token
    names exactly one entity (no index); Play/Save require a detail
    snapshot, Back accepts any card that carries a `back` origin."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_DETAIL_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    action, token = match.group(1), match.group(2)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _entry(context, token, update.effective_user.id, RJ_BACK_KINDS)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    if action == "back":
        await answer_callback(cq)
        await _render_back(update, context, entry, edit=True)
        return
    if entry.get("kind") != "detail":
        # play/save address one song; an entity token is not a song.
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    if action == "play":
        await _play_song(update, context, token, entry)
    else:
        await _save_song(update, context, token, entry)


# --- artist / playlist cards (U2 entry; U4 extends their origins) ---------------

async def on_rj_artist(update: Update, context: MyContext):
    """`rj:ar:<token>` — fetch and render the artist card (hero line +
    songs, five per page). Back follows the snapshot's origin (the song
    card that minted it)."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_ARTIST_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token = match.group(1)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _entry(context, token, update.effective_user.id, {"artist"})
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    await answer_callback(cq)
    try:
        data = await context.rj.artist(entry.get("name") or "")
    except RjError as exc:
        await _show_text(update, context, exc.message,
                         keyboards.rj_back_keyboard(token), edit=True)
        return
    name = data.get("name") or entry.get("name") or ""
    items = data.get("songs") or []
    if not items:
        await _show_text(
            update, context,
            copy.RJ_ARTIST_HEAD.format(name=escape_html(name)) + "\n\n"
            + copy.RJ_ARTIST_NO_SONGS,
            keyboards.rj_back_keyboard(token), edit=True)
        return
    entry = dict(entry, name=name, title=name, items=items,
                 followers=data.get("followers"), page=1)
    await _render_entity_page(update, context, entry, 1, edit=True)


async def on_rj_playlist(update: Update, context: MyContext):
    """`rj:pl:<token>` — fetch and render the public playlist card
    (title, owner/count, ordered songs). Back follows the snapshot's
    origin (search results in U3/U4, the song card here)."""
    cq = update.callback_query
    assert cq is not None
    match = re.match(RJ_PLAYLIST_CALLBACK_PATTERN, cq.data or "")
    assert match is not None
    token = match.group(1)
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_RJ_PRIVATE)
        return
    entry = _entry(context, token, update.effective_user.id, {"playlist"})
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    await answer_callback(cq)
    playlist_id = entry.get("playlist_id") or ""
    try:
        data = await context.rj.playlist(playlist_id)
    except RjError as exc:
        await _show_text(update, context, exc.message,
                         keyboards.rj_back_keyboard(token), edit=True)
        return
    title = data.get("title") or entry.get("title") or ""
    items = data.get("items") or []
    if not items:
        await _show_text(
            update, context,
            copy.RJ_PLAYLIST_HEAD.format(title=escape_html(title)) + "\n\n"
            + copy.RJ_PLAYLIST_NO_SONGS,
            keyboards.rj_back_keyboard(token), edit=True)
        return
    entry = dict(entry, title=title, owner=data.get("owner"),
                 count=data.get("count"), items=items, page=1)
    await _render_entity_page(update, context, entry, 1, edit=True)


# --- play ---------------------------------------------------------------------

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
        _release_busy(context, tg_id)


async def on_rj_row(update: Update, context: MyContext):
    """`rj:row:<token>:<i>` — Play row i of the rendered local page
    (feed, artist or playlist).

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
    entry = _list_entry(context, token, tg_id)
    if entry is None:
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    page_items = _page_items(entry)
    index = int(index_s)
    # i is the position on the RENDERED page (R2): an index past the
    # rows this card prints is stale, never a hidden item.
    if not 1 <= index <= len(page_items):
        await answer_callback(cq, copy.TOAST_RJ_STALE)
        return
    item = page_items[index - 1]
    if not _claim_busy(context, tg_id):
        await answer_callback(cq, copy.TOAST_RJ_BUSY)
        return
    await answer_callback(cq)

    registry = get_registry(context)
    task = registry.create(
        owner_user_id=tg_id, chat_id=tg_id, kind="radiojavan",
        input=item["id"], title=_task_title(item),
        # a delivery cannot be stopped mid-upload; no dead Cancel key.
        cancellable=False)
    markup = _list_markup(token, entry)
    worker = asyncio.create_task(
        _play_worker(context, task, tg_id, item, markup))
    registry.attach(task.token, worker)

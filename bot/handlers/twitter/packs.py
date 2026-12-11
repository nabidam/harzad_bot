"""`/gifs` — the user's X/Twitter GIF packs (cycle 003 U1/U2).

Private chat only. The menu lists every pack with its count (8 per page,
`gif:pl:<n>`) and the implicit **Unsorted** bucket when it holds anything;
a pack opens one card with **Send**; Send delivers the 10 newest GIFs and
carries **Send next 10** only while older rows remain (a keyset cursor, so
a removal mid-batch never makes the next batch skip or repeat one).

A delivered animation carries the pack keyboard (`gif:a:<gif_id>:<pack_id>`)
so one tap files or moves the GIF; `gif:k` pages beyond the six inline
packs. Every query is scoped by `tg_id`; every callback requires a private
chat and resolves the row by its owner.
"""
import asyncio
import re
import shutil
import tempfile
from logging import getLogger

from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

import cruds.gifs as gif_cruds
from bot.handlers.twitter import download as tw_download
from bot.handlers.twitter.download import (
    GIF_PACK_CARD_KEY,
    GIF_PACK_NAME_STATE,
    _db,
    _caption,
    _replace_card,
    refresh_pack_markup,
)
from connectors.twitter import TwError
from utils import copy, keyboards
from utils.ack import answer_callback
from utils.constants.keyboards import (
    GIF_ADD_PATTERN,
    GIF_DELETE_CONFIRM_PATTERN,
    GIF_DELETE_PATTERN,
    GIF_NEW_PATTERN,
    GIF_PACK_OPEN_PATTERN,
    GIF_PACKS_PAGE_PATTERN,
    GIF_PICK_PAGE_SIZE,
    GIF_PICK_PATTERN,
    GIF_REMOVE_PATTERN,
    GIF_RENAME_PATTERN,
    GIF_SEND_PATTERN,
)
from utils.custom_context import MyContext
from utils.helpers import escape_html
from utils.resend import flood_wait_seconds

logger = getLogger(__name__)

GIF_BATCH_SIZE = 10
GIF_MENU_PAGE_SIZE = 8
# Per-user send gate in bot_data (R9): a second tap while a batch is
# running only toasts, and the `finally` always clears it.
GIF_BUSY_KEY = "gif_sending"
# The running batch task per user id, in bot_data. The conversation never
# sees it (`on_gif_send` returns None); it exists so tests can await the
# job deterministically and is dropped when the task finishes.
GIF_JOBS_KEY = "gif_send_jobs"


def _private_ok(update: Update) -> bool:
    chat = update.effective_chat
    return chat is not None and getattr(chat, "type", None) == "private"


def _busy_set(context: MyContext) -> set:
    return context.application.bot_data.setdefault(GIF_BUSY_KEY, set())


def _claim_busy(context: MyContext, tg_id: int) -> bool:
    """False when this user already has a batch in flight (R9)."""
    busy = _busy_set(context)
    if tg_id in busy:
        return False
    busy.add(tg_id)
    return True


def _release_busy(context: MyContext, tg_id: int) -> None:
    _busy_set(context).discard(tg_id)


def _jobs(context: MyContext) -> dict:
    return context.application.bot_data.setdefault(GIF_JOBS_KEY, {})


def _spawn_job(context: MyContext, tg_id: int, coro) -> asyncio.Task:
    """Start the batch on the application loop and stash the task.

    `on_gif_send` must NOT return this task. PTB's `ConversationHandler`
    stores a handler's return value as the conversation state, and an
    `asyncio.Task` return becomes `PendingState`: while it runs
    `check_update` only matches WAITING handlers (this conversation has
    none), so the queued second tap would never reach the busy gate, it
    would never be answered, and every other update in the chat would be
    dropped until the batch finished. The task lives in `bot_data` keyed
    by user id instead — the fake application in tests has no
    `create_task`, so fall back to `asyncio.create_task` either way.

    Task creation failure releases the gate here: the job's own
    `finally` never runs, so a dead gate would block every later Send.
    The coroutine is closed so nothing is left un-awaited.
    """
    create = getattr(context.application, "create_task", None)
    try:
        if create is not None:
            try:
                task = create(coro)
            except TypeError:
                task = asyncio.create_task(coro)
        else:
            task = asyncio.create_task(coro)
    except Exception:
        coro.close()
        _release_busy(context, tg_id)
        raise
    jobs = _jobs(context)
    jobs[tg_id] = task

    def _drop(done, _jobs=jobs, _user=tg_id):
        if _jobs.get(_user) is done:
            _jobs.pop(_user, None)

    task.add_done_callback(_drop)
    return task


def _pack_name(pack) -> str:
    return pack.name if pack is not None else copy.GIF_UNSORTED


def _count_label(count: int) -> str:
    """'1 GIF' / '2 GIFs' — the delete card names the real count (R16 keys)."""
    if count == 1:
        return copy.GIF_DELETE_COUNT_ONE
    return copy.GIF_DELETE_COUNT_MANY.format(count=count)


async def _show_text(update: Update, context: MyContext, text: str,
                     markup, *, edit: bool) -> None:
    cq = update.callback_query
    if edit and cq is not None and cq.message is not None:
        try:
            await cq.message.edit_text(
                text=text, parse_mode=ParseMode.HTML, reply_markup=markup,
            )
            return
        except TelegramError:
            logger.debug("gifs: edit failed; sending fresh", exc_info=True)
    assert update.effective_chat is not None
    await context.bot.send_message(
        chat_id=update.effective_chat.id, text=text,
        parse_mode=ParseMode.HTML, reply_markup=markup,
    )


def _menu_entries(tg_id: int) -> list[tuple[str, str]]:
    """Every menu entry in render order: named packs (name-ordered) then
    the **Unsorted** bucket only while it holds GIFs."""
    items = _db(gif_cruds.list_packs_with_counts, tg_id) or []
    entries: list[tuple[str, str]] = [
        (copy.GIF_PACK_LINE.format(name=pack.name, count=count),
         f"gif:p:{pack.id}")
        for pack, count in items
    ]
    unsorted_count = _db(gif_cruds.count_gifs, tg_id, None) or 0
    if unsorted_count:
        entries.append((
            copy.GIF_PACK_LINE.format(
                name=copy.GIF_UNSORTED, count=unsorted_count),
            "gif:p:0"))
    return entries


def _menu_state(tg_id: int, page: int):
    """(page entries, pages, clamped page) — R8: 8 entries per page."""
    entries = _menu_entries(tg_id)
    pages = max(1, -(-len(entries) // GIF_MENU_PAGE_SIZE))
    page = min(max(1, page), pages)
    start = (page - 1) * GIF_MENU_PAGE_SIZE
    return entries[start:start + GIF_MENU_PAGE_SIZE], pages, page


async def _render_menu(update: Update, context: MyContext, *,
                       edit: bool, page: int = 1) -> tuple[int, int]:
    assert update.effective_user is not None
    entries, pages, page = _menu_state(update.effective_user.id, page)
    parts = [copy.GIF_MENU_TITLE]
    if pages > 1:
        parts.append(copy.GIF_MENU_PAGE.format(page=page, pages=pages))
    if entries:
        parts.append("\n".join(escape_html(label) for label, _ in entries))
    else:
        parts.append(copy.GIF_MENU_EMPTY)
    await _show_text(
        update, context, "\n\n".join(parts),
        keyboards.gif_menu_keyboard(entries, page=page, pages=pages),
        edit=edit)
    return page, pages


async def on_gifs_command(update: Update, context: MyContext) -> None:
    """`/gifs` — the first check is the chat type (no pack data in groups)."""
    if not _private_ok(update):
        message = update.effective_message
        if message is not None:
            await message.reply_text(copy.GIF_PRIVATE_ONLY)
        return
    await _render_menu(update, context, edit=False)


async def on_gif_menu(update: Update, context: MyContext):
    """`gif:menu` — re-read the packs and render the first page in place."""
    cq = update.callback_query
    if cq is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    await answer_callback(cq)
    await _render_menu(update, context, edit=True)
    return None


async def on_gifs_page(update: Update, context: MyContext):
    """`gif:pl:<page>` — one `/gifs` menu page (8 entries per page).

    A page past the end is clamped to the last page and answers a stale
    toast, so an old keyboard never leaves the user stranded."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_PACKS_PAGE_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    page = int(match.group(1))
    _, pages, clamped = _menu_state(update.effective_user.id, page)
    if clamped != page:
        await answer_callback(cq, copy.TOAST_GIF_STALE)
    else:
        await answer_callback(cq)
    await _render_menu(update, context, edit=True, page=clamped)
    return None


async def on_gif_new(update: Update, context: MyContext) -> int | None:
    """`gif:n:<gif_id>` — ask for a pack name; files the GIF on success."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_NEW_PATTERN, cq.data or "")
    assert match is not None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    gif_id = int(match.group(1))
    if _db(gif_cruds.get_gif, update.effective_user.id, gif_id) is None:
        await answer_callback(cq, copy.TOAST_GIF_NOT_FOUND)
        return None
    await answer_callback(cq)
    chat = update.effective_chat
    chat_id = chat.id if chat is not None else update.effective_user.id
    prompt = await context.bot.send_message(
        chat_id=chat_id,
        text="\n\n".join([copy.GIF_PACK_PROMPT, copy.GIF_PACK_PROMPT_HINT]),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboards.gif_name_prompt_keyboard(),
    )
    await _replace_card(context, {
        "kind": "new",
        "gif_id": gif_id,
        "prompt": (chat_id, getattr(prompt, "message_id", None)),
    })
    return GIF_PACK_NAME_STATE


async def on_gif_rename(update: Update, context: MyContext) -> int | None:
    """`gif:r:<pack_id>` — the pack card's Rename: prompt for the name.

    One name state serves create and rename (`GIF_PACK_CARD_KEY` with
    `kind:"rename"`); the typed text is finished by `on_gif_name_text`
    (or the group-1 fallback for a user who never sent /start). The
    prompt is stored in the card so `/cancel`, ✖ and a pasted link can
    clear it.
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_RENAME_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    pack_id = int(match.group(1))
    pack = _db(gif_cruds.get_pack, tg_id, pack_id) if pack_id else None
    if pack is None:
        await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
        return None
    await answer_callback(cq)
    chat = update.effective_chat
    chat_id = chat.id if chat is not None else tg_id
    prompt = await context.bot.send_message(
        chat_id=chat_id,
        text="\n\n".join([
            copy.GIF_RENAME_PROMPT.format(name=escape_html(pack.name)),
            copy.GIF_PACK_PROMPT_HINT,
        ]),
        parse_mode=ParseMode.HTML,
        reply_markup=keyboards.gif_name_prompt_keyboard(),
    )
    card_message = cq.message
    card_ref = None
    if card_message is not None and getattr(card_message, "message_id", None):
        card_ref = (getattr(card_message, "chat_id", None) or chat_id,
                    card_message.message_id)
    await _replace_card(context, {
        "kind": "rename",
        "pack_id": pack.id,
        "prompt": (chat_id, getattr(prompt, "message_id", None)),
        "card_ref": card_ref,
    })
    return GIF_PACK_NAME_STATE


async def on_gif_delete(update: Update, context: MyContext):
    """`gif:d:<pack_id>` — ask before deleting, naming the real count (R11)."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_DELETE_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    pack_id = int(match.group(1))
    pack = _db(gif_cruds.get_pack, tg_id, pack_id) if pack_id else None
    if pack is None:
        await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
        return None
    count = _db(gif_cruds.count_gifs, tg_id, pack.id) or 0
    await answer_callback(cq)
    await _show_text(
        update, context,
        copy.GIF_DELETE_CONFIRM.format(
            name=escape_html(pack.name), gifs=_count_label(count)),
        keyboards.gif_delete_confirm_keyboard(pack.id), edit=True)
    return None


async def on_gif_delete_confirm(update: Update, context: MyContext):
    """`gif:dc:<pack_id>` — delete the pack and its rows (DB cascade), then
    render a fresh menu. A foreign or vanished pack deletes nothing."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_DELETE_CONFIRM_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    pack_id = int(match.group(1))
    if not pack_id or _db(gif_cruds.get_pack, tg_id, pack_id) is None:
        await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
        return None
    ok, _ = _db(gif_cruds.delete_pack, tg_id, pack_id)
    if not ok:
        await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
        return None
    await answer_callback(cq, copy.TOAST_GIF_PACK_DELETED)
    await _render_menu(update, context, edit=True)
    return None


async def on_gif_remove(update: Update, context: MyContext):
    """`gif:x:<gif_id>` — remove one GIF from its pack (R12).

    Deletes the row (the pack's `updated_on` moves inside `delete_gif`),
    toasts, and edits the tapped animation's markup so that Remove key
    cannot be tapped again. A stale tap only toasts "no longer saved".
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_REMOVE_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    gif_id = int(match.group(1))
    if (not gif_id
            or _db(gif_cruds.get_gif, update.effective_user.id, gif_id) is None
            or not _db(gif_cruds.delete_gif, update.effective_user.id, gif_id)):
        await answer_callback(cq, copy.TOAST_GIF_NOT_FOUND)
        return None
    await answer_callback(cq, copy.TOAST_GIF_REMOVED)
    message = cq.message
    if message is None:
        return None
    # drop this GIF's own Remove key from the tapped message; any other
    # keys (a future annotation) survive.
    own = f"gif:x:{gif_id}"
    markup = getattr(message, "reply_markup", None)
    rows = []
    if markup is not None:
        for line in markup.inline_keyboard:
            kept = [b for b in line if b.callback_data != own]
            if kept:
                rows.append(kept)
    assert update.effective_chat is not None
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=getattr(message, "chat_id", None)
            or update.effective_chat.id,
            message_id=getattr(message, "message_id", None),
            reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        )
    except TelegramError:
        # the row is already gone; a failed markup edit is cosmetic
        logger.debug("gif remove markup edit failed", exc_info=True)
    return None


async def on_gif_add(update: Update, context: MyContext):
    """`gif:a:<gif_id>:<pack_id>` — file or move one GIF (0 = Unsorted).

    Owner + private-chat checks first; tapping the pack the GIF already
    sits in only toasts. On success the pack's `updated_on` moves (inside
    `set_gif_pack`) and the ORIGINAL animation's markup is re-rendered
    from the row's stored chat/message refs — so the ✓ follows the GIF
    even when the tap came from the picker page.
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_ADD_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    gif_id = int(match.group(1))
    pack_key = int(match.group(2))
    db_pack_id = None if pack_key == 0 else pack_key
    row = _db(gif_cruds.get_gif, tg_id, gif_id)
    if row is None:
        await answer_callback(cq, copy.TOAST_GIF_NOT_FOUND)
        return None
    pack = None
    if db_pack_id is not None:
        pack = _db(gif_cruds.get_pack, tg_id, db_pack_id)
        if pack is None:
            await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
            return None
    name = _pack_name(pack)
    if row.pack_id == db_pack_id:
        await answer_callback(cq, copy.TOAST_GIF_ALREADY.format(name=name))
        return None
    if not _db(gif_cruds.set_gif_pack, tg_id, gif_id, db_pack_id):
        # the target pack vanished between the two reads
        await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
        return None
    await answer_callback(cq, copy.TOAST_GIF_SAVED.format(name=name))
    message = cq.message
    tapped_the_animation = (
        message is not None
        and (getattr(message, "animation", None) is not None
             or (message.chat_id, message.message_id)
             == (row.chat_id, row.message_id)))
    if tapped_the_animation:
        # the tapped animation is the freshest ref (a duplicate link's older
        # copy must not steal the ✓): store and refresh this one.
        row.chat_id = getattr(message, "chat_id", None) or row.chat_id
        row.message_id = getattr(message, "message_id", None) or row.message_id
        _db(gif_cruds.upsert_gif, tg_id, tweet_id=row.tweet_id,
            media_index=row.media_index, tweet_url=row.tweet_url,
            chat_id=row.chat_id, message_id=row.message_id)
        await refresh_pack_markup(context.bot, tg_id, row, db_pack_id)
    else:
        await refresh_pack_markup(context.bot, tg_id, row, db_pack_id)
        if message is not None:
            # the picker page becomes the confirmation; dropping the pack
            # keys means a second tap cannot silently move the GIF again.
            try:
                await message.edit_text(
                    copy.GIF_PACK_SAVED.format(name=escape_html(name)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=keyboards.gif_menu_keyboard(
                        [(copy.BTN_GIF_BACK_PACKS, "gif:menu")]))
            except TelegramError:
                logger.debug("gif picker confirmation edit failed",
                             exc_info=True)
    return None


async def on_gif_pick(update: Update, context: MyContext):
    """`gif:k:<gif_id>:<page>` — the pack picker beyond the six inline keys.

    Page size 6 (the inline keyboard shows the first six, so More opens
    page 2). The picker is a fresh text message: the animation's own
    message cannot be edited into text. A pick here runs `on_gif_add`.
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_PICK_PATTERN, cq.data or "")
    if match is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    gif_id = int(match.group(1))
    page = max(1, int(match.group(2)))
    row = _db(gif_cruds.get_gif, tg_id, gif_id)
    if row is None:
        await answer_callback(cq, copy.TOAST_GIF_NOT_FOUND)
        return None
    packs = _db(gif_cruds.list_packs, tg_id) or []
    pages = max(1, -(-len(packs) // GIF_PICK_PAGE_SIZE))
    if page > pages:
        await answer_callback(cq, copy.TOAST_GIF_STALE)
        page = pages
    else:
        await answer_callback(cq)
    start = (page - 1) * GIF_PICK_PAGE_SIZE
    shown = packs[start:start + GIF_PICK_PAGE_SIZE]
    parts = [copy.GIF_PICK_TITLE]
    if pages > 1:
        parts.append(copy.GIF_PICK_PAGE.format(page=page, pages=pages))
    if not shown:
        parts.append(copy.GIF_PICK_EMPTY)
    editable = (cq.message is not None
                and getattr(cq.message, "text", None) is not None)
    await _show_text(
        update, context, "\n\n".join(parts),
        keyboards.gif_picker_keyboard(gif_id, shown, row.pack_id, page, pages),
        edit=editable)
    return None


async def on_gif_pack_open(update: Update, context: MyContext):
    """`gif:p:<pack_id>` — one pack card (pack id 0 = Unsorted)."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_PACK_OPEN_PATTERN, cq.data or "")
    assert match is not None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    pack_id = int(match.group(1))
    db_pack_id = None if pack_id == 0 else pack_id
    pack = None
    if db_pack_id is not None:
        pack = _db(gif_cruds.get_pack, tg_id, db_pack_id)
        if pack is None:
            await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
            return None
    count = _db(gif_cruds.count_gifs, tg_id, db_pack_id) or 0
    await answer_callback(cq)
    name = escape_html(_pack_name(pack))
    if count:
        text = copy.GIF_PACK_DETAIL.format(name=name, count=count)
    else:
        text = "\n\n".join([f"🎞 <b>{name}</b>", copy.GIF_PACK_EMPTY])
    await _show_text(update, context, text,
                     keyboards.gif_pack_detail_keyboard(pack_id, count),
                     edit=True)


async def _resend_gif(bot, client, gif, chat_id: int):
    """Deliver one stored GIF by its Telegram handle (R5/R14).

    A rejected handle is re-fetched from the wire exactly ONCE (the same
    media index of the same tweet, under the same byte cap), the row's
    `file_id` is updated, and that upload is the delivery. A second
    failure returns None so the batch counts it instead of retrying
    forever. A flood (`RetryAfter`) is the caller's stop signal and is
    never swallowed here.
    """
    kwargs = {
        "caption": _caption(gif.author),
        "parse_mode": ParseMode.HTML,
        "width": gif.width or None,
        "height": gif.height or None,
        "duration": gif.duration_sec or None,
        "reply_markup": keyboards.gif_remove_keyboard(gif.id),
    }
    if gif.file_id:
        try:
            return await bot.send_animation(
                chat_id=chat_id, animation=gif.file_id, **kwargs)
        except RetryAfter:
            raise
        except TelegramError:
            logger.warning("gif file_id rejected; re-fetching once",
                           exc_info=True)
    if client is None:
        return None
    staging = tempfile.mkdtemp(prefix="twgif-")
    try:
        media = await client.fetch_media(gif.tweet_id)
        item = next(
            (row for row in media or [] if row.media_index == gif.media_index),
            None)
        if item is None:
            return None
        path = await client.download_media(
            item, staging, max_bytes=tw_download.GIF_MAX_BYTES)
        with open(path, "rb") as handle:
            message = await bot.send_animation(
                chat_id=chat_id, animation=handle, **kwargs)
    except RetryAfter:
        raise
    except (TwError, TelegramError, OSError):
        logger.warning("gif re-fetch failed; counted once", exc_info=True)
        return None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    file_id = getattr(getattr(message, "animation", None), "file_id", None)
    if file_id:
        _db(gif_cruds.upsert_gif, gif.tg_id,
            tweet_id=gif.tweet_id, media_index=gif.media_index,
            tweet_url=gif.tweet_url, file_id=file_id)
    return message


async def _send_batch_job(update: Update, context: MyContext, cq,
                          tg_id: int, pack_id: int, before_id: int) -> None:
    """The background job wrapper: the per-user gate is always released."""
    try:
        await _send_batch(update, context, cq, tg_id, pack_id, before_id)
    finally:
        _release_busy(context, tg_id)


async def on_gif_send(update: Update, context: MyContext):
    """`gif:s:<pack_id>:<before_gif_id>` — start one batch of 10.

    `before_gif_id=0` starts at the newest; every next batch is the keyset
    page below the last handled id (a removal mid-batch cannot skip a
    row). One batch per user at a time (R9): the gate is claimed here,
    synchronously, and the batch runs as a background job so the gate is
    still held when the queued second tap is processed; that tap only
    toasts busy. The job releases the gate in its `finally`.

    Always returns None: this handler sits on the shared callback chain
    inside `main_conversation_handler`, and a return value would become
    the conversation state — a Task return (`PendingState`) would swallow
    the queued second tap (no busy toast) and every other update in the
    chat until the batch finished. The task is stashed in `bot_data` for
    the tests (see `_spawn_job`).
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(GIF_SEND_PATTERN, cq.data or "")
    assert match is not None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    if not _claim_busy(context, tg_id):
        await answer_callback(cq, copy.TOAST_GIF_BUSY)
        return None
    _spawn_job(context, tg_id, _send_batch_job(
        update, context, cq, tg_id,
        int(match.group(1)), int(match.group(2))))
    return None


async def _send_batch(update: Update, context: MyContext, cq, tg_id: int,
                      pack_id: int, before_id: int) -> None:
    db_pack_id = None if pack_id == 0 else pack_id
    pack = None
    if db_pack_id is not None:
        pack = _db(gif_cruds.get_pack, tg_id, db_pack_id)
        if pack is None:
            await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
            return
    rows = _db(gif_cruds.list_gifs, tg_id, db_pack_id,
               limit=GIF_BATCH_SIZE, before_id=before_id) or []
    if not rows:
        await answer_callback(cq, copy.TOAST_GIF_NO_MORE)
        name = escape_html(_pack_name(pack))
        if before_id:
            # A late "next" page past the oldest row: the pack is not empty,
            # so show the exhausted-page line with a Back button, never the
            # empty-pack card.
            text = "\n\n".join([f"🎞 <b>{name}</b>", copy.GIF_NO_OLDER])
            markup = keyboards.gif_batch_keyboard(
                pack_id, before_id, more=False)
        else:
            text = "\n\n".join([f"🎞 <b>{name}</b>", copy.GIF_PACK_EMPTY])
            markup = keyboards.gif_pack_detail_keyboard(pack_id, 0)
        await _show_text(update, context, text, markup, edit=True)
        return
    await answer_callback(cq)
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id
    client = context.application.bot_data.get("tw_client")
    sent = failed = 0
    flooded: int | None = None
    total = len(rows)
    # The keyset cursor is the last HANDLED row: an unsent flood row and
    # every older row stay reachable from the next batch.
    cursor = 0
    for gif in rows:
        try:
            message = await _resend_gif(context.bot, client, gif, chat_id)
        except RetryAfter as err:
            # R9: an honest stop — report the seconds, keep the cursor on
            # the last delivered row so Next resumes exactly there.
            flooded = flood_wait_seconds(err)
            logger.warning("gif batch flood-stopped after %s", sent)
            break
        if message is None:
            failed += 1
        else:
            sent += 1
        cursor = gif.id
    more = bool(_db(gif_cruds.list_gifs, tg_id, db_pack_id,
                    limit=1, before_id=cursor))
    if flooded is not None and failed:
        # A dead handle before the flood must stay visible (R14): the
        # wait line carries the failed count too.
        text = copy.GIF_BATCH_FLOOD_PARTIAL.format(
            seconds=flooded, sent=sent, total=total, failed=failed)
    elif flooded is not None:
        text = copy.GIF_BATCH_FLOOD.format(
            seconds=flooded, sent=sent, total=total)
    elif failed:
        text = copy.GIF_BATCH_PARTIAL.format(sent=sent, total=total)
    else:
        text = copy.GIF_BATCH_SENT.format(count=sent)
    await _show_text(
        update, context, text,
        keyboards.gif_batch_keyboard(pack_id, cursor, more), edit=True)
    return None

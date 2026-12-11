"""`/gifs` — the user's X/Twitter GIF packs (cycle 003 U1).

Private chat only. The menu lists every pack with its count and the
implicit **Unsorted** bucket when it holds anything; a pack opens one card
with **Send**; Send delivers the 10 newest GIFs and carries **Send next
10** only while older rows remain (a keyset cursor, so a removal mid-batch
never makes the next batch skip or repeat one).

Every query is scoped by `tg_id`; every callback requires a private chat.
"""
import re
from logging import getLogger

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import TelegramError

import cruds.gifs as gif_cruds
from bot.handlers.twitter.download import (
    GIF_PACK_CARD_KEY,
    GIF_PACK_NAME_STATE,
    _db,
    _caption,
)
from utils import copy, keyboards
from utils.ack import answer_callback
from utils.custom_context import MyContext
from utils.helpers import escape_html

logger = getLogger(__name__)

GIF_BATCH_SIZE = 10


def _private_ok(update: Update) -> bool:
    chat = update.effective_chat
    return chat is not None and getattr(chat, "type", None) == "private"


def _pack_name(pack) -> str:
    return pack.name if pack is not None else copy.GIF_UNSORTED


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


def _menu_parts(tg_id: int):
    items = _db(gif_cruds.list_packs_with_counts, tg_id) or []
    packs: list[tuple[str, str]] = []
    lines: list[str] = []
    for pack, count in items:
        label = copy.GIF_PACK_LINE.format(name=pack.name, count=count)
        packs.append((label, f"gif:p:{pack.id}"))
        lines.append(escape_html(label))
    unsorted_count = _db(gif_cruds.count_gifs, tg_id, None) or 0
    if unsorted_count:
        label = copy.GIF_PACK_LINE.format(
            name=copy.GIF_UNSORTED, count=unsorted_count)
        packs.append((label, "gif:p:0"))
        lines.append(escape_html(label))
    return items, packs, lines


async def _render_menu(update: Update, context: MyContext, *,
                       edit: bool) -> None:
    assert update.effective_user is not None
    items, packs, lines = _menu_parts(update.effective_user.id)
    parts = [copy.GIF_MENU_TITLE]
    if items or lines:
        parts.append("\n".join(lines))
    else:
        parts.append(copy.GIF_MENU_EMPTY)
    await _show_text(update, context, "\n\n".join(parts),
                     keyboards.gif_menu_keyboard(packs), edit=edit)


async def on_gifs_command(update: Update, context: MyContext) -> None:
    """`/gifs` — the first check is the chat type (no pack data in groups)."""
    if not _private_ok(update):
        message = update.effective_message
        if message is not None:
            await message.reply_text(copy.GIF_PRIVATE_ONLY)
        return
    await _render_menu(update, context, edit=False)


async def on_gif_menu(update: Update, context: MyContext):
    """`gif:menu` — re-read the packs and render the menu in place."""
    cq = update.callback_query
    if cq is None:
        return None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    await answer_callback(cq)
    await _render_menu(update, context, edit=True)


async def on_gif_new(update: Update, context: MyContext) -> int | None:
    """`gif:n:<gif_id>` — ask for a pack name; files the GIF on success."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(r"^gif:n:(\d+)$", cq.data or "")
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
    context.user_data[GIF_PACK_CARD_KEY] = {
        "kind": "new",
        "gif_id": gif_id,
        "prompt": (chat_id, getattr(prompt, "message_id", None)),
    }
    return GIF_PACK_NAME_STATE


async def on_gif_pack_open(update: Update, context: MyContext):
    """`gif:p:<pack_id>` — one pack card (pack id 0 = Unsorted)."""
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(r"^gif:p:(\d+)$", cq.data or "")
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
                     keyboards.gif_pack_card_keyboard(pack_id, count),
                     edit=True)


async def on_gif_send(update: Update, context: MyContext):
    """`gif:s:<pack_id>:<before_gif_id>` — send one batch of 10.

    `before_gif_id=0` starts at the newest; every next batch is the keyset
    page below the last sent id (a removal mid-batch cannot skip a row).
    """
    cq = update.callback_query
    if cq is None:
        return None
    match = re.match(r"^gif:s:(\d+):(\d+)$", cq.data or "")
    assert match is not None
    if not _private_ok(update):
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    pack_id = int(match.group(1))
    before_id = int(match.group(2))
    db_pack_id = None if pack_id == 0 else pack_id
    pack = None
    if db_pack_id is not None:
        pack = _db(gif_cruds.get_pack, tg_id, db_pack_id)
        if pack is None:
            await answer_callback(cq, copy.TOAST_GIF_PACK_NOT_FOUND)
            return None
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
            markup = keyboards.gif_pack_card_keyboard(pack_id, 0)
        await _show_text(update, context, text, markup, edit=True)
        return None
    await answer_callback(cq)
    assert update.effective_chat is not None
    chat_id = update.effective_chat.id
    sent = failed = 0
    for gif in rows:
        if not gif.file_id:
            failed += 1
            continue
        try:
            await context.bot.send_animation(
                chat_id=chat_id, animation=gif.file_id,
                caption=_caption(gif.author),
                parse_mode=ParseMode.HTML,
                width=gif.width or None, height=gif.height or None,
                duration=gif.duration_sec or None,
            )
            sent += 1
        except TelegramError:
            logger.warning("gif re-send failed", exc_info=True)
            failed += 1
    last_id = rows[-1].id
    more = bool(_db(gif_cruds.list_gifs, tg_id, db_pack_id,
                    limit=1, before_id=last_id))
    total = len(rows)
    if failed:
        text = copy.GIF_BATCH_PARTIAL.format(sent=sent, total=total)
    else:
        text = copy.GIF_BATCH_SENT.format(count=sent)
    await _show_text(
        update, context, text,
        keyboards.gif_batch_keyboard(pack_id, last_id, more), edit=True)
    return None

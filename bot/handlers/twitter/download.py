"""Pasted X/Twitter GIF link -> Telegram animation (+ the naming state).

A link is one registered `twitter_gif` task: the status message carries
the standard Cancel row, the worker streams each MP4 under the chat size
cap, probes it locally (`ffprobe`: no audio stream = GIF), sends it as an
animation, and — in a private chat — records the row and swaps the
animation's markup to the GIF's own pack buttons.

The pack-name prompt is a typed state (`GIF_PACK_NAME_STATE`) shared with
the group-1 fallback: a user who never sent /start can still tap
+ New pack and type the name, because the fallback text handler owns it.
"""
import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from logging import getLogger

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

import cruds.gifs as gif_cruds
from bot.handlers.youtube.flow import MAX_SEND_MB
from connectors.db import get_db
from connectors.twitter import TwError, TwMediaTooLarge
from utils import copy, keyboards, progress
from utils.ack import answer_callback
from utils.constants.states import GIF_PACK_NAME_STATE, HOME_STATE
from utils.custom_context import MyContext
from utils.helpers import escape_html
from utils.resend import flood_wait_seconds
from utils.tasks import CANCELLED, DONE, FAILED, get_registry

logger = getLogger(__name__)

# user_data slot for the pending naming prompt:
#   {"kind": "new"|"rename", "gif_id"|"pack_id": int,
#    "prompt": (chat_id, message_id)}
GIF_PACK_CARD_KEY = "gif_pack_card"
GIF_PACK_NAME_MAX = 40
GIF_MAX_BYTES = MAX_SEND_MB * 1024 * 1024

_TWEET_ID_RE = re.compile(r"(?:/status|/statuses)/(\d{1,20})(?:\D|$)")


class ProbeError(Exception):
    """`ffprobe` could not read the staged media."""


def parse_tweet_id(url: str) -> str | None:
    """The numeric status id in an X/Twitter URL, or None.

    Only the id ever reaches the network — the URL itself is never sent.
    """
    match = _TWEET_ID_RE.search(url or "")
    return match.group(1) if match else None


def probe_has_audio(path: str) -> bool:
    """True when the media has an audio stream (then it is not a GIF).

    Shells out to ffprobe's JSON stream list; unreadable media raises
    ProbeError (the handler counts it, never guesses).
    """
    if not path or not os.path.isfile(path):
        raise ProbeError("media file is missing")
    ffprobe = shutil.which("ffprobe")
    if ffprobe is None:
        raise ProbeError("ffprobe is not available")
    try:
        result = subprocess.run(
            [ffprobe, "-v", "error", "-show_streams", "-of", "json", path],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProbeError("ffprobe could not run") from exc
    if result.returncode != 0:
        raise ProbeError("ffprobe could not read this media")
    try:
        data = json.loads(result.stdout or "{}")
    except ValueError as exc:
        raise ProbeError("ffprobe returned invalid JSON") from exc
    streams = data.get("streams")
    if not isinstance(streams, list) or not streams:
        raise ProbeError("this media has no readable streams")
    return any(
        isinstance(stream, dict) and stream.get("codec_type") == "audio"
        for stream in streams
    )


# --- DB helpers --------------------------------------------------------------

def _db(fn, *args, **kwargs):
    """Run one cruds call on a short-lived session (each query is scoped
    by `tg_id` inside cruds)."""
    for db in get_db():
        return fn(db, *args, **kwargs)
    return None


def _duration_sec(duration_ms: int) -> int:
    return max(0, int(duration_ms or 0) // 1000)


def _caption(author: str) -> str:
    return copy.GIF_CAPTION.format(author=escape_html(author or "X"))


def _probe(context: MyContext):
    """The injected probe wins (tests never monkeypatch the module)."""
    return (context.application.bot_data.get("tw_probe")
            or probe_has_audio)


# --- status / delivery -------------------------------------------------------

async def _edit_status(context: MyContext, chat_id: int,
                       message_id: int | None, text: str,
                       markup) -> None:
    if not message_id:
        return
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text,
            parse_mode=ParseMode.HTML, reply_markup=markup,
        )
    except TelegramError:
        logger.debug("gif status edit failed", exc_info=True)


async def _send_animation(bot, chat_id: int, item, path: str):
    with open(path, "rb") as handle:
        return await bot.send_animation(
            chat_id=chat_id, animation=handle, **_animation_kwargs(item))


def _animation_kwargs(item) -> dict:
    """The caption/dimension fields every re-send of one media shares."""
    return {
        "caption": _caption(item.author),
        "parse_mode": ParseMode.HTML,
        "width": item.width or None,
        "height": item.height or None,
        "duration": _duration_sec(item.duration_ms) or None,
    }


async def _resend_stored(bot, chat_id: int, file_id: str, item):
    """A repeat link: re-send the stored Telegram handle.

    No media download and no new row — the bytes never leave Telegram;
    `_save_row` below then refreshes this row's chat/message refs (and
    never touches its `pack_id`)."""
    return await bot.send_animation(
        chat_id=chat_id, animation=file_id, **_animation_kwargs(item))


def _save_row(tg_id: int, item, message, chat_id: int):
    file_id = getattr(getattr(message, "animation", None), "file_id", None)
    return _db(
        gif_cruds.upsert_gif, tg_id,
        tweet_id=item.tweet_id, media_index=item.media_index,
        tweet_url=item.tweet_url, author=item.author, file_id=file_id,
        width=item.width or None, height=item.height or None,
        duration_sec=_duration_sec(item.duration_ms),
        chat_id=chat_id, message_id=getattr(message, "message_id", None),
    )


def _pack_markup(tg_id: int, gif_id: int, current_pack_id: int | None):
    """The GIF's own buttons: existing packs (six inline), New, More."""
    packs = _db(gif_cruds.list_packs, tg_id) or []
    return keyboards.gif_pack_keyboard(
        gif_id, packs[:keyboards.GIF_INLINE_PACKS], current_pack_id,
        more=len(packs) > keyboards.GIF_INLINE_PACKS)


async def refresh_pack_markup(bot, tg_id: int, row,
                              pack_id: int | None) -> None:
    """Re-render a stored GIF's message markup from its stored refs.

    `pack_id` is the filed pack after the change (the caller's row object
    may still carry the pre-tap value)."""
    if row is None or not row.chat_id or not row.message_id:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=row.chat_id, message_id=row.message_id,
            reply_markup=_pack_markup(tg_id, row.id, pack_id),
        )
    except TelegramError:
        logger.debug("gif markup refresh failed", exc_info=True)


async def _attach_pack_markup(bot, tg_id: int, chat_id: int, message,
                              row) -> None:
    message_id = getattr(message, "message_id", None)
    if row is None or not message_id:
        return
    try:
        await bot.edit_message_reply_markup(
            chat_id=chat_id, message_id=message_id,
            reply_markup=_pack_markup(tg_id, row.id, row.pack_id),
        )
    except TelegramError:
        logger.debug("gif markup edit failed", exc_info=True)


def _status_stages():
    """Ticker stages; each replacement is a callable taking elapsed seconds."""
    return [
        (progress.STAGE_RESOLVING,
         lambda elapsed: copy.GIF_RESOLVING.format(elapsed=elapsed)),
        (progress.STAGE_SLOW,
         lambda elapsed: copy.GIF_SLOW.format(elapsed=elapsed)),
        (progress.STAGE_STILL_WORKING,
         lambda elapsed: copy.GIF_STILL_WORKING.format(elapsed=elapsed)),
    ]


async def _gif_task(context: MyContext, task, chat_id: int, tg_id: int,
                    tweet_id: str, private: bool) -> None:
    registry = get_registry(context)
    bot = context.bot
    client = context.application.bot_data.get("tw_client")
    status_id = task.status_message_id
    send_markup = (keyboards.home_tasks_row_keyboard()
                   if private else None)
    if client is None:
        await _edit_status(context, chat_id, status_id, copy.GIF_FAILED,
                           send_markup)
        registry.finish(task.token, FAILED, note="failed")
        return

    staging = tempfile.mkdtemp(prefix="twgif-")
    sent = failed = total = 0
    # R14: every unusable media is counted by reason, so the whole-tweet
    # card can be specific and a partial failure can say N of M.
    too_large = unreadable = 0
    flooded: int | None = None
    cancelled = False
    outcome: tuple[str, str] | None = None
    try:
        async with progress.status_ticker(
            bot, chat_id, status_id,
            stages=_status_stages(),
            reply_markup=keyboards.task_cancel_keyboard(task.token),
            parse_mode=ParseMode.HTML,
        ):
            try:
                media = await client.fetch_media(tweet_id)
            except TwError as exc:
                outcome = ("error", exc.message)
                media = []
            if outcome is None and not media:
                outcome = ("nogif", copy.GIF_NOT_A_GIF)
            if outcome is None:
                total = len(media)
                task.touch(phase="downloading", item_total=total)
                probe = _probe(context)
                for item in media:
                    if task.cancel_event.is_set():
                        cancelled = True
                        break
                    # A row already stored for this media (same user,
                    # tweet and index) wins: with a `file_id` it is a
                    # repeat link, so the stored handle is re-sent and
                    # the media is never fetched again. A row without a
                    # handle (an earlier failure) downloads normally and
                    # the row is updated in place.
                    try:
                        stored = (_db(gif_cruds.find_gif, tg_id,
                                      item.tweet_id, item.media_index)
                                  if private else None)
                    except Exception:
                        # the lookup is an optimization: a DB hiccup means
                        # download normally, never abort the whole batch.
                        logger.warning("gif repeat lookup failed",
                                       exc_info=True)
                        stored = None
                    try:
                        if stored is not None and stored.file_id:
                            message = await _resend_stored(
                                bot, chat_id, stored.file_id, item)
                        else:
                            path = await client.download_media(
                                item, staging, max_bytes=GIF_MAX_BYTES)
                            try:
                                has_audio = await asyncio.to_thread(probe, path)
                            except ProbeError:
                                failed += 1
                                unreadable += 1
                                continue
                            if has_audio:
                                # a sound video is not a GIF, not a media failure
                                continue
                            message = await _send_animation(
                                bot, chat_id, item, path)
                    except TwMediaTooLarge:
                        # over MAX_SEND_MB: dropped and counted (R14)
                        failed += 1
                        too_large += 1
                        continue
                    except TwError:
                        # 403/404/410, a network miss: dropped and counted
                        failed += 1
                        continue
                    except RetryAfter as err:
                        # A flood is a stop signal, not a per-media failure:
                        # firing the remaining sends would only lengthen the
                        # 429 storm. Report the wait, never sleep here.
                        logger.warning("gif send flood-stopped", exc_info=True)
                        flooded = flood_wait_seconds(err)
                        break
                    except TelegramError:
                        logger.warning("gif send failed", exc_info=True)
                        failed += 1
                        continue
                    sent += 1
                    task.touch(item_done=sent)
                    if private:
                        try:
                            row = _save_row(tg_id, item, message, chat_id)
                            await _attach_pack_markup(
                                bot, tg_id, chat_id, message, row)
                        except Exception:
                            # delivery already happened; the library row is
                            # the only thing at risk — never resend
                            logger.warning("gif row capture failed",
                                           exc_info=True)
    except Exception:
        # A crash must still end the task honestly: the status message is
        # the only user signal and a `running` row in /tasks misleads.
        logger.exception("gif task crashed")
        outcome = ("error", copy.GIF_FAILED)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if outcome is None:
        if cancelled:
            outcome = ("cancelled", copy.GIF_CANCELLED)
        elif flooded is not None:
            # R9/R14: honest stop — the wait seconds and how many arrived.
            outcome = ("partial", copy.GIF_MEDIA_FLOOD.format(
                seconds=flooded, sent=sent, total=total))
        elif sent == 0 and failed and too_large == failed:
            outcome = ("error", copy.GIF_MEDIA_TOO_LARGE)
        elif sent == 0 and failed and unreadable == failed:
            outcome = ("error", copy.GIF_MEDIA_UNREADABLE)
        elif sent == 0 and failed:
            outcome = ("error", copy.GIF_FAILED)
        elif sent == 0:
            outcome = ("nogif", copy.GIF_NOT_A_GIF)
        elif failed:
            outcome = ("partial", copy.GIF_PARTIAL.format(
                sent=sent, total=total))
        else:
            outcome = ("sent", copy.GIF_SENT_COUNT.format(count=sent))
    kind, text = outcome
    await _edit_status(context, chat_id, status_id, text, send_markup)
    terminal = {
        "sent": DONE, "partial": DONE, "nogif": DONE,
        "cancelled": CANCELLED, "error": FAILED,
    }[kind]
    note = {
        "sent": "sent", "partial": "partial", "nogif": "no gif",
        "cancelled": "cancelled", "error": "failed",
    }[kind]
    registry.finish(task.token, terminal, note=note)


async def run_twitter_gif_download(update: Update, context: MyContext,
                                   url: str) -> None:
    """Start one registered `twitter_gif` task for a pasted status URL."""
    assert update.effective_user is not None
    assert update.effective_chat is not None
    message = update.effective_message
    tweet_id = parse_tweet_id(url)
    if tweet_id is None:
        if message is not None:
            await message.reply_text(
                copy.GIF_INVALID, parse_mode=ParseMode.HTML,
                reply_markup=keyboards.home_tasks_row_keyboard(),
            )
        return
    chat_id = update.effective_chat.id
    tg_id = update.effective_user.id
    private = update.effective_chat.type == "private"
    registry = get_registry(context)
    task = registry.create(
        owner_user_id=tg_id, chat_id=chat_id, kind="twitter_gif",
        input=url, retry_payload={"url": url},
    )
    try:
        status = await context.bot.send_message(
            chat_id=chat_id, text=copy.GIF_ACCEPTED,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboards.task_cancel_keyboard(task.token),
        )
    except TelegramError:
        logger.warning("gif status send failed", exc_info=True)
        registry.finish(task.token, FAILED, note="failed")
        return
    task.touch(status_message_id=getattr(status, "message_id", None),
               phase="resolving")
    worker = asyncio.create_task(
        _gif_task(context, task, chat_id, tg_id, tweet_id, private))
    registry.attach(task.token, worker)


# --- pack-name state ---------------------------------------------------------

def _clean_name(raw: str | None) -> tuple[str | None, str | None]:
    """Trim + collapse whitespace, then the 1–40 / control-char rules."""
    name = " ".join(str(raw or "").split())
    if not name:
        return None, copy.GIF_PACK_NAME_EMPTY
    if len(name) > GIF_PACK_NAME_MAX:
        return None, copy.GIF_PACK_NAME_LONG
    if any(ord(char) < 32 or ord(char) == 127 for char in name):
        return None, copy.GIF_PACK_NAME_CONTROL
    return name, None


async def _replace_card(context: MyContext, card: dict) -> None:
    """Store a new naming card, retiring any prompt it replaces.

    A user can tap Rename/Create twice; the first prompt message must not
    stay live with a `gif:cx` that would cancel the new card."""
    previous = context.user_data.get(GIF_PACK_CARD_KEY)
    if isinstance(previous, dict):
        await _edit_prompt(
            context, previous.get("prompt"), copy.GIF_PACK_CANCELLED)
    context.user_data[GIF_PACK_CARD_KEY] = card


async def _edit_prompt(context: MyContext, prompt, text: str) -> None:
    if not prompt:
        return
    chat_id, message_id = prompt
    try:
        await context.bot.edit_message_text(
            chat_id=chat_id, message_id=message_id, text=text,
            parse_mode=ParseMode.HTML,
        )
    except TelegramError:
        logger.debug("gif prompt edit failed", exc_info=True)


async def _refresh_renamed_pack(context: MyContext, tg_id: int,
                                pack_id: int, name: str, card_ref) -> None:
    """A rename is visible everywhere: the pack card the Rename came from,
    the menu on its next render, and every delivered animation's pack keys."""
    count = _db(gif_cruds.count_gifs, tg_id, pack_id) or 0
    if card_ref:
        chat_id, message_id = card_ref
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id, message_id=message_id,
                text=copy.GIF_PACK_DETAIL.format(
                    name=escape_html(name), count=count),
                parse_mode=ParseMode.HTML,
                reply_markup=keyboards.gif_pack_detail_keyboard(
                    pack_id, count),
            )
        except TelegramError:
            logger.debug("gif rename card edit failed", exc_info=True)
    rows = _db(gif_cruds.list_gifs, tg_id, pack_id, limit=10_000) or []
    for row in rows:
        await refresh_pack_markup(context.bot, tg_id, row, row.pack_id)


async def _complete_rename(context: MyContext, tg_id: int, pack_id: int,
                           name: str, prompt, card_ref=None) -> bool:
    """Rename the pack the card names (validation already done).

    The DB's case-insensitive unique index is authoritative: a duplicate
    (including the two-tab race that surfaces as `rename_pack -> False`)
    keeps both the prompt and the card so the user can pick another name.
    A pack that vanished meanwhile expires the prompt."""
    if not pack_id or _db(gif_cruds.get_pack, tg_id, pack_id) is None:
        context.user_data.pop(GIF_PACK_CARD_KEY, None)
        await _edit_prompt(context, prompt, copy.TOAST_GIF_PACK_NOT_FOUND)
        return False
    if not _db(gif_cruds.rename_pack, tg_id, pack_id, name):
        existing = _db(gif_cruds.find_pack, tg_id, name)
        if existing is not None and existing.id != pack_id:
            await _edit_prompt(
                context, prompt,
                copy.GIF_PACK_NAME_TAKEN.format(
                    name=escape_html(existing.name)))
            return False
        context.user_data.pop(GIF_PACK_CARD_KEY, None)
        await _edit_prompt(context, prompt, copy.TOAST_GIF_PACK_NOT_FOUND)
        return False
    context.user_data.pop(GIF_PACK_CARD_KEY, None)
    await _edit_prompt(
        context, prompt, copy.GIF_PACK_RENAMED.format(name=escape_html(name)))
    await _refresh_renamed_pack(context, tg_id, pack_id, name, card_ref)
    return True


async def _complete_name(update: Update, context: MyContext, card: dict) -> bool:
    """Validate the typed name, create the pack, file the GIF.

    Returns True on success (the card is popped); False keeps the prompt
    in place with an honest error line.
    """
    assert update.effective_user is not None
    tg_id = update.effective_user.id
    message = update.effective_message
    raw = message.text if message is not None else None
    name, error = _clean_name(raw)
    prompt = card.get("prompt")
    if error is not None:
        await _edit_prompt(context, prompt, error)
        return False
    kind = card.get("kind")
    if kind == "rename":
        return await _complete_rename(
            context, tg_id, int(card.get("pack_id") or 0), name, prompt,
            card.get("card_ref"))
    if kind != "new":
        context.user_data.pop(GIF_PACK_CARD_KEY, None)
        await _edit_prompt(context, prompt, copy.GIF_PACK_NAME_EXPIRED)
        return False
    gif_id = int(card.get("gif_id") or 0)
    gif_row = _db(gif_cruds.get_gif, tg_id, gif_id)
    if gif_row is None:
        context.user_data.pop(GIF_PACK_CARD_KEY, None)
        await _edit_prompt(context, prompt, copy.TOAST_GIF_NOT_FOUND)
        return False
    pack = _db(gif_cruds.create_pack, tg_id, name)
    if pack is None:
        existing = _db(gif_cruds.find_pack, tg_id, name)
        shown = escape_html(existing.name if existing is not None else name)
        await _edit_prompt(
            context, prompt, copy.GIF_PACK_NAME_TAKEN.format(name=shown))
        return False
    if not _db(gif_cruds.set_gif_pack, tg_id, gif_id, pack.id):
        # The pack was just created for this GIF; leaving it behind would
        # list an empty pack the user never asked for.
        _db(gif_cruds.delete_pack, tg_id, pack.id)
        context.user_data.pop(GIF_PACK_CARD_KEY, None)
        await _edit_prompt(context, prompt, copy.TOAST_GIF_NOT_FOUND)
        return False
    context.user_data.pop(GIF_PACK_CARD_KEY, None)
    await refresh_pack_markup(context.bot, tg_id, gif_row, pack.id)
    await _edit_prompt(
        context, prompt, copy.GIF_PACK_SAVED.format(name=escape_html(name)))
    return True


def _card(context: MyContext) -> dict | None:
    card = context.user_data.get(GIF_PACK_CARD_KEY)
    return card if isinstance(card, dict) else None


async def on_gif_name_text(update: Update, context: MyContext) -> int | None:
    """`GIF_PACK_NAME_STATE` TEXT handler (also reached before /start via
    the group-1 fallback, which has no state to return)."""
    card = _card(context)
    if card is None:
        message = update.effective_message
        if message is not None:
            await message.reply_text(
                copy.GIF_PACK_NAME_EXPIRED, parse_mode=ParseMode.HTML,
                reply_markup=keyboards.home_tasks_row_keyboard(),
            )
        return HOME_STATE
    ok = await _complete_name(update, context, card)
    return HOME_STATE if ok else GIF_PACK_NAME_STATE


async def on_gif_name_fallback(update: Update, context: MyContext) -> None:
    """Group-1 fallback: complete a pending private prompt, else no-op."""
    chat = update.effective_chat
    if chat is None or getattr(chat, "type", None) != "private":
        return
    card = _card(context)
    if card is None:
        return
    await _complete_name(update, context, card)


async def on_gif_cancel_command(update: Update, context: MyContext) -> None:
    """`/cancel` in group 1: clear a pending naming card, silent otherwise."""
    card = context.user_data.pop(GIF_PACK_CARD_KEY, None)
    if card is None:
        return
    await _edit_prompt(context, card.get("prompt"), copy.GIF_PACK_CANCELLED)


async def on_gif_cancel(update: Update, context: MyContext) -> int | None:
    """`gif:cx` — the naming prompt's ✖: cancel and go Home."""
    cq = update.callback_query
    if cq is None:
        return None
    chat = update.effective_chat
    if chat is None or getattr(chat, "type", None) != "private":
        # every gif:* callback enforces the chat boundary before acting
        await answer_callback(cq, copy.TOAST_GIF_PRIVATE)
        return None
    card = context.user_data.pop(GIF_PACK_CARD_KEY, None)
    await answer_callback(cq)
    if card is not None:
        await _edit_prompt(context, card.get("prompt"),
                           copy.GIF_PACK_CANCELLED)
    return HOME_STATE


async def on_gif_link_handoff(update: Update, context: MyContext) -> int | None:
    """A pasted link during naming: drop the card, run the dispatcher."""
    context.user_data.pop(GIF_PACK_CARD_KEY, None)
    from bot.handlers import dispatch
    await dispatch.handle_link(update, context)
    return HOME_STATE

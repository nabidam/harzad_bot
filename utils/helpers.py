import html
import io
import logging
import os
import random

import httpx
from telegram import InputFile, ReactionTypeEmoji
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ExtBot

from PIL import Image
from configurations.settings import (
    HOST_ROOT,
    HOSTNAME,
    MINIAPP_URL,
    PROXY_LIST,
)

from utils.constants import LOGIN

import urllib.parse

def create_requirement_folders():
    """create requirement folders"""
    current_directory = os.getcwd()

    download_directory = f"{current_directory}/download"
    download_directory_is_exist = os.path.exists(download_directory)
    if not download_directory_is_exist:
        os.makedirs(download_directory)

    login_directory = f"{current_directory}/{LOGIN.lower()}"
    login_directory_is_exist = os.path.exists(login_directory)
    if not login_directory_is_exist:
        os.makedirs(login_directory)

def stringify_none_str(str):
    return str if str is not None else ""

async def react_message(update, bot: ExtBot, emoji: str):
    """Add an emoji reaction to the update's message (Bot API 6.0).

    Reactions are decorative: Telegram only accepts emoji from its
    reaction set (anything else -> BadRequest: Reaction_invalid), so
    swallow the error instead of breaking the handler flow.
    """
    if update.effective_message is None or update.effective_chat is None:
        return
    try:
        await bot.set_message_reaction(
            chat_id=update.effective_chat.id,
            message_id=update.effective_message.message_id,
            reaction=ReactionTypeEmoji(emoji=emoji),
        )
    except TelegramError as err:
        logging.warning(f"Could not set reaction {emoji!r}: {err}")

def body_sent_before_timeout(err: TelegramError) -> bool:
    """True when a send timed out while WAITING FOR THE RESPONSE, after
    the request body had been fully written (an httpx ReadTimeout under
    the telegram.error.TimedOut).

    PTB's httpx transport keeps the httpx exception as the TimedOut's
    __cause__. A read timeout means the whole body already left our socket
    (via the egress proxy): the backend is still completing the send, so
    the media is still going to arrive. It must be counted as delivered —
    reporting a failure (and offering Retry) makes the "failed" media show
    up anyway, possibly right when the user sends the NEXT link
    (incident 2026-11-17 13:14), and a retry would send it twice.
    Write/connect timeouts mean the body never fully left: a real failure.
    """
    cause = err.__cause__
    while cause is not None:
        if isinstance(cause, httpx.ReadTimeout):
            return True
        cause = cause.__cause__
    return False

def escape_md(text):
    # The full Markdown-V2 special set, escaped explicitly: re.escape()
    # only escapes regex-special characters and its set changed across
    # Python versions (3.7 dropped `_`, `!`, `>`, ...), which silently
    # produced unescaped MDv2 specials -> Telegram parse errors.
    mdv2_specials = set(r"\_*[]()~`>#+-=|{}.!")
    return "".join(
        "\\" + ch if ch in mdv2_specials else ch for ch in str(text)
    )

def escape_html(text):
    """Escape user-provided text so it is safe inside an HTML parse-mode message."""
    return html.escape(str(text), quote=False)

async def send_msg(bot, receiver, msg):
    await bot.send_message(chat_id=receiver, text=msg)

async def send_md_msg(bot, receiver, msg, keyboard = None):
    text = escape_md(msg)

    await bot.send_message(chat_id=receiver, text=text, parse_mode=ParseMode.MARKDOWN_V2, reply_markup=keyboard)

async def send_html_msg(bot, receiver, msg, keyboard = None):
    """Send a message using HTML parse mode.

    Bot-authored templates may contain HTML tags; anything user-provided
    must be escaped with escape_html() before being formatted in.
    """
    await bot.send_message(chat_id=receiver, text=msg, parse_mode=ParseMode.HTML, reply_markup=keyboard)

async def send_image(bot: ExtBot, receiver, image, caption = None, keyboard = None):
    await bot.send_photo(
        chat_id=receiver,
        photo=image,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=keyboard,
        protect_content=False,
    )

def next_proxy() -> str:
    if not PROXY_LIST or PROXY_LIST == "None":
        return ""
    proxies = [p.strip() for p in PROXY_LIST.split(",") if p.strip()]
    if proxies:
        return random.choice(proxies)
    return ""

def prepare_link(path):
    """Public URL for a downloaded file (the >50 MB fallback card).

    Files live under HOST_ROOT and the Mini App serves that tree at
    /downloads/ (web/app.py:handle_download_file), so the link is
    `<public base>/downloads/<path relative to HOST_ROOT>`. The public
    base is MINIAPP_URL when configured (the tunnel/domain the bot is
    registered on); HOSTNAME is the legacy fallback for setups without a
    Mini App. Every segment is URL-quoted — titles carry spaces, `#`,
    `?` and non-Latin text.

    Incident 2026-12-11: the old HOST_ROOT→HOSTNAME swap produced
    `http://localhost//mp3s<name>.mp3` — a dead host plus a double
    slash and a path that did not match the file on disk.
    """
    base = (MINIAPP_URL or HOSTNAME).rstrip("/")
    relative = os.path.relpath(path, HOST_ROOT)
    if relative.startswith(os.pardir):
        # Not under the served tree (shouldn't happen): expose the bare
        # name rather than leaking the filesystem layout.
        relative = os.path.basename(path)
    return f"{base}/downloads/{urllib.parse.quote(relative)}"


def prepare_cover(video_path):
    """Prepare the yt-dlp thumbnail written next to a video for Telegram
    (Bot API 8.3, used as both the inline `thumbnail` and the persistent
    `cover`).

    Covers must be a JPEG under 512x512 px and 200 KB, so the image is
    downscaled and re-encoded in memory. yt-dlp names the thumbnail after
    the video with a .jpg/.jpeg/.webp/.png extension (YouTube currently
    serves .webp). Returns a fresh in-memory InputFile, or None when no
    thumbnail exists — the video then ships without one instead of failing.
    """
    base = os.path.splitext(video_path)[0]
    thumb = next(
        (base + ext for ext in (".jpg", ".jpeg", ".webp", ".png") if os.path.isfile(base + ext)),
        None,
    )
    if thumb is None:
        return None
    try:
        img = Image.open(thumb).convert("RGB")
        img.thumbnail((480, 480), Image.LANCZOS)
        buf = io.BytesIO()
        for quality in (85, 70, 55):
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=quality)
            if buf.tell() <= 190_000:
                break
        return InputFile(buf.getvalue(), filename="cover.jpg")
    except Exception:
        logging.getLogger(__name__).debug("Could not prepare cover from %s", thumb, exc_info=True)
        return None
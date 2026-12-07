"""`/radiojavan` — the chat entry to the catalog page (cycle 001 U7).

Telegram allows one chat menu button (already "Open Harzad"), so the bot
entry is this command plus the in-app link. The reply carries a Web App
button straight to `<MINIAPP_URL>/radiojavan` (R11).
"""
from logging import getLogger

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from telegram.ext import ContextTypes

from configurations import settings
from utils import copy

logger = getLogger(__name__)


def _button_url() -> str:
    """The Web App URL, or "" when the Mini App is not configured."""
    base = (settings.MINIAPP_URL or "").rstrip("/")
    return base + "/radiojavan" if base else ""


async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/radiojavan: open the catalog page in the Mini App."""
    assert update.effective_chat is not None
    url = _button_url()
    markup = None
    if url:
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(copy.RJ_OPEN_BUTTON,
                                 web_app=WebAppInfo(url=url)),
        ]])
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text=copy.RJ_COMMAND_BODY if markup else copy.RJ_COMMAND_OFFLINE,
        parse_mode="HTML",
        reply_markup=markup,
    )
    return None

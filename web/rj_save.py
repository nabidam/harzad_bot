"""Save-to-My-music for the RadioJavan catalog (cycle 001 U3, KJ5).

One save = download the row's mp3 `link` to the download staging folder,
deliver it to the owner's Telegram chat, record the library row
(`rj:<id>`, source "radiojavan") with the returned file ref, and delete
the staging file — cover included — in `finally` (R8: no RadioJavan media
bytes survive a save).

The media URL is resolved server-side from the numeric song id; the
client never supplies a URL. Bytes are never buffered in memory.
"""
import asyncio
import uuid
from logging import getLogger
from pathlib import Path

from telegram.constants import ChatAction

from configurations.settings import DOWNLOAD_MP3_PATH
from utils import library as mlib
from utils.decorators import join_pending_db_work
from utils.storage import cleanup_media
from web.rj_client import (
    RjClient,
    RjError,
    RjUnavailable,
    _valid_media_url,
)

logger = getLogger(__name__)

SOURCE = "radiojavan"
STAGING_PREFIX = "rj-"
CHUNK = 64 * 1024
CANONICAL = "This save failed. Try again."
UPLOAD_FAILED = "Telegram refused the upload. Try again."
# Telegram's own audio ceiling; a longer/hostile body never fills the disk.
MAX_BYTES = 50 * 1024 * 1024


def staging_paths(song_id: str, nonce: str) -> tuple[Path, Path]:
    """(mp3, cover) staging paths. `cleanup_media(mp3)` removes both.

    The nonce keeps two users saving the same song at the same time from
    writing the same file; the `rj-` prefix is the GC/R8 contract."""
    base = Path(DOWNLOAD_MP3_PATH) / f"{STAGING_PREFIX}{song_id}-{nonce}"
    return base.with_suffix(".mp3"), base.with_suffix(".jpg")


def _fields(item: dict, api: RjClient) -> dict:
    cover = item.get("cover_url")
    duration = item.get("duration_sec")
    return dict(
        title=item.get("title") or "",
        artist=item.get("artist") or "",
        album=item.get("album") or "",
        duration_sec=int(duration) if duration else None,
        # the library cover proxy fetches this server-side; it must stay a
        # media-host URL we would also accept for streaming
        cover_url=cover if cover and _valid_media_url(cover,
                                                      api.media_hosts) else None,
        spotify_url=None,
        source=SOURCE,
    )


def _file_ref(message, tg_id: int) -> tuple | None:
    try:
        audio = getattr(message, "audio", None)
        file_id = getattr(audio, "file_id", None) if audio else None
        message_id = getattr(message, "message_id", None)
        if isinstance(file_id, str) and file_id and message_id is not None:
            return (file_id, tg_id, message_id)
    except Exception:
        logger.debug("could not read file refs from the save response",
                     exc_info=True)
    return None


async def _download(api: RjClient, url: str, dest: Path) -> Path:
    """Stream the media URL into `dest`. Raises RjUnavailable on a wrong
    status/content-type; connection failures ride up to the caller."""
    headers = {"Accept": "audio/*, */*"}
    async with api.session().get(
            url, headers=headers, proxy=api.proxy, timeout=api.timeout,
            allow_redirects=False) as resp:
        if resp.status != 200:
            raise RjUnavailable()
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0]
        ctype = ctype.strip().lower()
        if ctype and not (ctype.startswith("audio/")
                          or ctype.endswith("octet-stream")):
            raise RjUnavailable()
        dest.parent.mkdir(parents=True, exist_ok=True)
        total = 0
        with dest.open("wb") as handle:
            async for chunk in resp.content.iter_chunked(CHUNK):
                total += len(chunk)
                if total > MAX_BYTES:
                    raise RjUnavailable()
                handle.write(chunk)
    if dest.stat().st_size == 0:
        raise RjUnavailable()
    return dest


async def _cover_file(api: RjClient, item: dict, dest: Path) -> Path | None:
    """Reproducible JPEG thumbnail for the Telegram upload (≤480 px)."""
    url = item.get("cover_url")
    if not url or not _valid_media_url(url, api.media_hosts):
        return None
    from web import app as webapp  # lazy: web.app imports this module

    data = await asyncio.to_thread(webapp._fetch_cover_image, url, api.proxy)
    if not data:
        return None
    dest.write_bytes(data)
    return dest


async def _deliver(bot, tg_id: int, song_id: str, *, api: RjClient,
                   save: bool, reply_markup=None,
                   status: dict | None = None) -> dict:
    """The one delivery path behind Play and Save (plan 002 §6 U1).

    `save=False` is Play: the mp3 as an audio message, carrying
    `reply_markup`, with no cover fetch and no library row (R3).
    `save=True` is Save: audio + the `rj:<id>` row (R4). `status` (the
    web job entry) is updated in place when given.
    """
    mp3, cover_path = staging_paths(song_id, uuid.uuid4().hex[:10])
    track_key = f"rj:{song_id}"
    file_ref = None
    try:
        detail = await api.song(song_id)
        item = detail["item"]
        if status is not None:
            status["state"] = "downloading"
        media_url = await api.media_url(song_id)
        await _download(api, media_url, mp3)
        # Chat cards are text-only: only Save uploads a thumbnail.
        cover = await _cover_file(api, item, cover_path) if save else None

        if status is not None:
            status["state"] = "sending"
        await bot.send_chat_action(chat_id=tg_id,
                                   action=ChatAction.UPLOAD_VOICE)
        with mp3.open("rb") as handle:
            message = await bot.send_audio(
                chat_id=tg_id,
                audio=handle,
                thumbnail=str(cover) if cover else None,
                title=item.get("title") or None,
                performer=item.get("artist") or None,
                duration=int(item["duration_sec"]) if item.get(
                    "duration_sec") else None,
                reply_markup=reply_markup,
                protect_content=False,
            )
        file_ref = _file_ref(message, tg_id)
        if save:
            mlib.record_track_delivery(tg_id, track_key, _fields(item, api),
                                       file_ref)
            # the job only reports done once the row is readable: a poll's
            # `done` must be followed by `saved:true` / a My-music row (R9).
            # The upsert is soft-failing, so this is a bounded wait.
            await join_pending_db_work()
        return {"state": "done", "track_key": track_key, "error": None,
                "file_ref": file_ref}
    except RjError as exc:
        logger.warning("RJ %s failed for %s: %s",
                       "save" if save else "play", song_id, exc.message)
        return {"state": "error", "track_key": track_key,
                "error": exc.message, "file_ref": None}
    except Exception:
        logger.exception("RJ delivery failed for %s", song_id)
        return {"state": "error", "track_key": track_key,
                "error": CANONICAL, "file_ref": None}
    finally:
        # R8: the staging file never outlives the send; media_and_cover
        # also removes the sibling rj-<id>.jpg thumbnail.
        cleanup_media(str(mp3))


async def deliver_rj_song(bot, tg_id: int, song_id: str, *, api: RjClient,
                          save: bool, reply_markup=None) -> dict:
    """Deliver one RadioJavan song to `tg_id`.

    Returns `{state: "done"|"error", track_key: "rj:<id>", error,
    file_ref}`; never raises. `reply_markup` is attached to the
    `send_audio` in both modes (the list keyboard for chat Play).
    """
    return await _deliver(bot, tg_id, song_id, api=api, save=save,
                          reply_markup=reply_markup)


async def save_rj_song(bot, tg_id: int, song_id: str, *, api: RjClient,
                       status: dict | None = None) -> dict:
    """Resolve, download, deliver, record — one RadioJavan song.

    `status` (the job entry) is updated in place so the poll endpoint can
    report `downloading` -> `sending` -> `done`/`error`. Returns
    `{state, track_key, error, file_ref}`; never raises.
    """
    return await _deliver(bot, tg_id, song_id, api=api, save=True,
                          status=status)


__all__ = ["save_rj_song", "deliver_rj_song", "staging_paths", "SOURCE",
           "CANONICAL"]

"""X/Twitter GIF reader (plan 003 §4.1).

A thin aiohttp reader for X's public syndication endpoint and the tweet's
MP4 variants. The client never fetches a user-supplied URL: it builds the
API call from a validated numeric tweet id and takes media URLs only from
the response, then re-checks them against a media-host allowlist before
downloading.

Failure contract (mirrored by the chat handlers):
- HTTP 404 / a non-Tweet object -> TwNotFound (404)
- HTTP 400 / a non-numeric id -> TwInvalid (400, validation)
- HTTP 200 with a bare `{}`, 429/5xx, non-JSON, timeout or network
  error -> TwUnavailable (502)
- a media stream over the caller's byte cap -> TwMediaTooLarge (413)
Upstream bodies never reach the user.
"""
import asyncio
import json
import os
from dataclasses import dataclass
from logging import getLogger
from urllib.parse import urlsplit

import aiohttp

logger = getLogger(__name__)

TWITTER_TOKEN = "a"
TWITTER_API_BASE = "https://cdn.syndication.twimg.com"
TWITTER_PROXY = ""
TWITTER_UA = "harzad-bot/1.0"
TWITTER_MEDIA_HOSTS = ("video.twimg.com",)
TWITTER_CONNECT_TIMEOUT = 10.0
TWITTER_READ_TIMEOUT = 20.0
TWITTER_MEDIA_READ_TIMEOUT = 60.0

TWITTER_TIMEOUT = aiohttp.ClientTimeout(
    total=None, connect=TWITTER_CONNECT_TIMEOUT,
    sock_connect=TWITTER_CONNECT_TIMEOUT, sock_read=TWITTER_READ_TIMEOUT,
)
TWITTER_MEDIA_TIMEOUT = aiohttp.ClientTimeout(
    total=None, connect=TWITTER_CONNECT_TIMEOUT,
    sock_connect=TWITTER_CONNECT_TIMEOUT,
    sock_read=TWITTER_MEDIA_READ_TIMEOUT,
)

NOT_FOUND = "That tweet doesn't exist, or it's private."
INVALID = "That link isn't a valid X post."
UNAVAILABLE = "X isn't answering right now. Try again in a moment."
MEDIA_GONE = "This GIF couldn't be downloaded."
MEDIA_TOO_LARGE = "This GIF is too large to send in chat."


class TwError(Exception):
    """An X failure already translated to the client contract."""

    status: int = 502
    message: str = UNAVAILABLE

    def __init__(self, message: str | None = None):
        super().__init__(message or self.message)
        if message:
            self.message = message


class TwNotFound(TwError):
    status = 404
    message = NOT_FOUND


class TwInvalid(TwError):
    status = 400
    message = INVALID


class TwUnavailable(TwError):
    status = 502
    message = UNAVAILABLE


class TwMediaTooLarge(TwError):
    """One media crossed the caller's byte cap — dropped and counted."""

    status = 413
    message = MEDIA_TOO_LARGE


@dataclass(frozen=True)
class TwMedia:
    tweet_id: str
    media_index: int
    author: str
    tweet_url: str
    mp4_url: str
    width: int
    height: int
    duration_ms: int


def _int(value) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class TwitterClient:
    """One client (and one aiohttp session) per application instance.

    `base`, `proxy` and `media_hosts` are injected so each test points at
    its own fake upstream — module settings are never re-imported.
    """

    def __init__(self, base: str = TWITTER_API_BASE, proxy: str = "",
                 timeout: aiohttp.ClientTimeout | None = None,
                 media_hosts: tuple[str, ...] = TWITTER_MEDIA_HOSTS):
        self.base = (base or TWITTER_API_BASE).rstrip("/")
        self.proxy = proxy or None
        self.timeout = timeout or TWITTER_TIMEOUT
        self.media_hosts = tuple(media_hosts)
        self._session: aiohttp.ClientSession | None = None

    # -- plumbing ----------------------------------------------------------
    def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"Accept": "application/json",
                         "User-Agent": TWITTER_UA},
            )
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    def _media_url_ok(self, url: str) -> bool:
        """Allowlist + scheme check for a response-supplied media URL.

        https is required for the real CDN; a loopback host injected by
        tests is the only `http` allowed.
        """
        if not isinstance(url, str) or not url:
            return False
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if not host or parts.scheme not in ("http", "https"):
            return False
        if not any(host == h.lstrip(".") or host.endswith("." + h.lstrip("."))
                   for h in self.media_hosts):
            return False
        if parts.scheme == "http" and host not in ("127.0.0.1", "localhost"):
            return False
        return True

    # -- tweet -------------------------------------------------------------
    async def fetch_media(self, tweet_id: str) -> list[TwMedia]:
        """The tweet's silent-candidate MP4 variants, highest bitrate first.

        Every mediaDetails entry with an MP4 variant becomes one TwMedia;
        the local audio probe (in the handler) is the GIF classifier.
        """
        tweet_id = str(tweet_id or "")
        if not tweet_id.isdigit() or len(tweet_id) > 20:
            raise TwInvalid()
        session = self.session()
        try:
            async with session.get(
                self.base + "/tweet-result",
                params={"id": tweet_id, "lang": "en",
                        "token": TWITTER_TOKEN},
                proxy=self.proxy,
                timeout=self.timeout,
            ) as resp:
                if resp.status == 404:
                    raise TwNotFound()
                if resp.status == 400:
                    raise TwInvalid()
                if resp.status >= 400:
                    logger.warning("X syndication answered %s", resp.status)
                    raise TwUnavailable()
                text = await resp.text()
        except asyncio.TimeoutError:
            raise TwUnavailable()
        except aiohttp.ClientError:
            logger.warning("X syndication unreachable", exc_info=True)
            raise TwUnavailable()
        try:
            data = json.loads(text)
        except ValueError:
            logger.warning("X syndication returned non-JSON")
            raise TwUnavailable()
        # a bare `{}` (the no-token capture) is unavailable, not "deleted"
        if not isinstance(data, dict) or not data:
            raise TwUnavailable()
        if data.get("__typename") != "Tweet":
            raise TwNotFound()
        details = data.get("mediaDetails")
        if details is None:
            return []
        if not isinstance(details, list):
            raise TwUnavailable()
        user = data.get("user") if isinstance(data.get("user"), dict) else {}
        author = str(user.get("screen_name") or "").strip()
        tweet_url = (f"https://x.com/{author}/status/{tweet_id}"
                     if author else f"https://x.com/i/status/{tweet_id}")
        media: list[TwMedia] = []
        for index, item in enumerate(details):
            if not isinstance(item, dict):
                continue
            info = item.get("video_info")
            if not isinstance(info, dict):
                continue
            variants = info.get("variants")
            if not isinstance(variants, list):
                continue
            mp4s = [
                v for v in variants
                if isinstance(v, dict)
                and v.get("content_type") == "video/mp4"
                and isinstance(v.get("url"), str)
            ]
            if not mp4s:
                continue
            best = max(mp4s, key=lambda v: _int(v.get("bitrate")) or 0)
            url = best["url"]
            if not self._media_url_ok(url):
                logger.warning("X media host refused: %s",
                               urlsplit(url).hostname)
                continue
            original = item.get("original_info")
            original = original if isinstance(original, dict) else {}
            media.append(TwMedia(
                tweet_id=tweet_id,
                media_index=index,
                author=author,
                tweet_url=tweet_url,
                mp4_url=url,
                width=_int(original.get("width")) or 0,
                height=_int(original.get("height")) or 0,
                duration_ms=_int(info.get("duration_millis")) or 0,
            ))
        return media

    # -- media -------------------------------------------------------------
    async def download_media(self, media: TwMedia, dest_dir: str, *,
                             max_bytes: int) -> str:
        """Stream one MP4 into `dest_dir` under `max_bytes`.

        The returned path is staging only — the handler deletes it after
        Telegram accepts the animation.
        """
        if not self._media_url_ok(media.mp4_url):
            raise TwUnavailable(MEDIA_GONE)
        if not isinstance(max_bytes, int) or max_bytes <= 0:
            raise TwInvalid("Media byte cap is not configured.")
        os.makedirs(dest_dir, exist_ok=True)
        safe_id = "".join(c for c in media.tweet_id if c.isdigit()) or "0"
        path = os.path.join(
            dest_dir, f"twgif-{safe_id}-{media.media_index}.mp4")
        session = self.session()
        written = 0
        ok = False
        try:
            async with session.get(
                media.mp4_url, proxy=self.proxy,
                timeout=TWITTER_MEDIA_TIMEOUT, allow_redirects=False,
            ) as resp:
                # No redirects: the media allowlist covers the URL we send,
                # and a redirect could walk off it. The CDN serves the MP4
                # directly, so a 3xx is a dropped media, not a follow.
                if not self._media_url_ok(str(resp.url)):
                    raise TwUnavailable(MEDIA_GONE)
                if resp.status in (403, 404, 410) or 300 <= resp.status < 400:
                    raise TwUnavailable(MEDIA_GONE)
                if resp.status >= 400:
                    logger.warning("X media answered %s", resp.status)
                    raise TwUnavailable(MEDIA_GONE)
                with open(path, "wb") as handle:
                    async for chunk in resp.content.iter_chunked(65536):
                        written += len(chunk)
                        if written > max_bytes:
                            raise TwMediaTooLarge()
                        handle.write(chunk)
            ok = True
            return path
        except asyncio.TimeoutError:
            raise TwUnavailable(MEDIA_GONE)
        except aiohttp.ClientError:
            logger.warning("X media unreachable", exc_info=True)
            raise TwUnavailable(MEDIA_GONE)
        finally:
            if not ok:
                try:
                    os.unlink(path)
                except OSError:
                    pass

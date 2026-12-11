"""Shared yt-dlp configuration.

Used by both the chat handler (bot/handlers/youtube/download.py) and the
Mini App API (web/app.py) so the two flows download identical files.
"""
import os

from configurations.settings import (
    DOWNLOAD_MP3_PATH,
    DOWNLOAD_VIDEO_PATH,
    YT_COOKIE_FILE,
    YT_JS_RUNTIMES,
    YT_PROXY,
)


def proxy_opts() -> dict:
    """The yt-dlp `proxy` option for YouTube traffic.

    Datacenter egress (the VPS) gets hit by YouTube's "Sign in to confirm
    you're not a bot" wall, which is per-IP and cannot be fixed with
    visitor cookies — every request has to leave through a proxy that
    YouTube accepts. Empty YT_PROXY = direct egress (the dev box's own
    xray on 127.0.0.1:10808 is set through .env).
    """
    return {'proxy': YT_PROXY} if YT_PROXY else {}


def js_runtime_opts() -> dict:
    """The yt-dlp `js_runtimes` option for YouTube challenge solving (EJS).

    yt-dlp 2026 runs YouTube's player/signature JavaScript through an
    external runtime; without one, extraction is degraded and YouTube
    intermittently answers "Video unavailable" (incident 2026-12-10).
    Empty YT_JS_RUNTIMES = let yt-dlp pick its default (deno from PATH).
    """
    if not YT_JS_RUNTIMES:
        return {}
    runtimes: dict[str, dict] = {}
    for item in YT_JS_RUNTIMES.split(','):
        name, _, path = item.strip().partition(':')
        name = name.strip().lower()
        if not name:
            continue
        runtimes[name] = {'path': path.strip()} if path.strip() else {}
    return {'js_runtimes': runtimes} if runtimes else {}


def video_opts(max_height: int = 720) -> dict:
    """yt-dlp options for a video download capped at `max_height`.

    mp4 only: Telegram's sendVideo demotes webm to a plain document
    (no player, no streaming, no cover/thumbnail).
    """
    return {
        'format': f'bestvideo[ext=mp4][height<={max_height}]+bestaudio[ext=m4a]/best[ext=mp4][height<={max_height}]',
        'outtmpl': os.path.join(DOWNLOAD_VIDEO_PATH, '%(title)s.%(ext)s'),
        'cookiefile': YT_COOKIE_FILE,
        # thumbnail file next to the video, reused as the Telegram video cover
        'writethumbnail': True,
        **proxy_opts(),
        **js_runtime_opts(),
    }


def audio_opts() -> dict:
    """yt-dlp options for an audio-only download (WebApp v2 spec §4.3
    `audio_best`). m4a first (Telegram's sendAudio plays it natively),
    any audio container as the fallback — the chat's mp3 flow keeps its
    own pipeline, this one serves the app."""
    return {
        'format': 'bestaudio[ext=m4a]/bestaudio',
        'outtmpl': os.path.join(DOWNLOAD_MP3_PATH, '%(title)s.%(ext)s'),
        'cookiefile': YT_COOKIE_FILE,
        **proxy_opts(),
        **js_runtime_opts(),
    }


# ---------------------------------------------------------------------------
# Per-video options (WebApp v2 spec §4.3, extended): the SPA probes the
# video first (probe_youtube) and sends a MODE + HEIGHT (+ subtitles)
# selection that reflects what THIS video actually offers. The legacy
# semantic `target` labels below stay supported (chat flow, older builds).
# ---------------------------------------------------------------------------

# `heights a video offers in mp4` — the format Telegram plays natively.
# Probing is per-video (user decision 2026-11-28): the static chip row was
# replaced by real options.
VALID_HEIGHTS = (144, 240, 360, 480, 720, 1080, 1440, 2160)


def subs_opts(langs: list[str]) -> dict:
    """Write + embed subtitles for `langs` (best available per language).
    The FFmpegEmbedSubtitles postprocessor is a no-op when a language is
    missing, so a too-optimistic selection degrades to a plain video."""
    return {
        'writesubtitles': True,
        'writeautomaticsub': True,
        'subtitleslangs': langs,
        'subtitlesformat': 'vtt/best',
        'postprocessors': [{'key': 'FFmpegEmbedSubtitles'}],
    }


def opts_for_options(options: dict) -> dict:
    """The yt-dlp options for a job's `options` dict.

    Two shapes (mutually exclusive, validated in web/app.py):
      legacy:  {"target": <TARGETS label>}  -> opts_for_target
      per-video: {"mode": "video"|"audio", "height": int (video only),
                    "subtitles": bool}
    Subtitle languages are chosen at download time in web/app.py (it has
    the extracted info); `subtitles_opts_for` is the shared picker.
    """
    target = options.get("target")
    if target is not None:
        return opts_for_target(target)
    mode = options.get("mode")
    if mode == "audio":
        return audio_opts()
    if mode == "video":
        height = options.get("height") or 720
        o = video_opts(int(height))
        if options.get("subtitles"):
            o.update(subs_opts(subtitles_opts_for(None)))
        return o
    return opts_for_target(None)  # the v1 default (720p mp4)


def subtitles_opts_for(info: dict | None) -> list[str]:
    """Which subtitle languages to fetch for this video: English first,
    then up to two more (manual subs before auto-captions). `None` = no
    info yet (pre-extraction) -> the conservative "en"; a dict without
    subtitles -> [] (nothing to fetch; the caller skips the
    post-processing)."""
    if info is None:
        return ["en"]
    manual = list((info.get("subtitles") or {}).keys())
    auto = [k for k in (info.get("automatic_captions") or {}).keys()
            if not k.endswith("-orig")]
    langs: list[str] = []
    for pool in (manual, auto):
        for lang in pool:
            if lang not in langs:
                langs.append(lang)
    if not langs:
        return []
    ranked = sorted(langs, key=lambda l: (0 if l == "en" else 1, l))
    return ranked[:3]


def probe_youtube(url: str) -> dict:
    """Per-video capability probe (WebApp v2 §4.3, per-video options):
    one `extract_info` without download, condensed to what the SPA can
    render as options. Raises ValueError with a user-facing message on
    failure (the endpoint maps it to a 400)."""
    from yt_dlp import YoutubeDL, utils as ytdl_utils

    opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'cookiefile': YT_COOKIE_FILE,
        **proxy_opts(),
        **js_runtime_opts(),
    }
    with YoutubeDL(opts) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
        except ytdl_utils.DownloadError:
            raise ValueError("Could not fetch that link. Check it and try again.")
    if info.get("_type") == "playlist":
        raise ValueError("Playlists aren't supported in the app yet — paste a single video link.")
    formats = info.get("formats") or []
    heights = sorted(
        {f["height"] for f in formats
         if f.get("height") and f.get("ext") == "mp4"
         and f.get("vcodec") not in (None, "none")},
        reverse=True,
    )[:8]
    has_m4a = any(f.get("ext") == "m4a" and f.get("vcodec") == "none"
                  for f in formats)
    return {
        "title": info.get("title"),
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "video_heights": heights,
        "audio": has_m4a,
        "subtitles": subtitles_opts_for(info),
    }


# POST /api/jobs `options.target` (WebApp v2 spec §4.3): the SPA sends a
# semantic label, never a raw format string; the mapping lives HERE so
# the client cannot reach into yt-dlp's grammar. Static list (no
# per-video probing) — predictable, zero added latency.
TARGETS = {
    'video_1080': lambda: video_opts(1080),
    'video_720': lambda: video_opts(720),
    'video_480': lambda: video_opts(480),
    'video_360': lambda: video_opts(360),
    'audio_best': audio_opts,
    'default': lambda: video_opts(720),  # the v1 behavior
}


def opts_for_target(target: str | None) -> dict:
    """The yt-dlp options for one `options.target` (None = default)."""
    if target is None:
        target = 'default'
    if target not in TARGETS:
        raise KeyError(target)
    return TARGETS[target]()


YDL_OPTS = video_opts(720)

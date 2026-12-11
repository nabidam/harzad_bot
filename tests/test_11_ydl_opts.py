"""#11 utils.youtube_dl.YDL_OPTS — shape + real downloads.

The live tests hit YouTube through the box proxy; run with `pytest -m live`.
"""
import glob
import os
import shutil
import time

import pytest
from mutagen import File as MutagenFile

from configurations.settings import DOWNLOAD_MP3_PATH, DOWNLOAD_VIDEO_PATH, YT_COOKIE_FILE
from utils.youtube_dl import TARGETS, YDL_OPTS, audio_opts, opts_for_target

VIDEO_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"  # "Me at the zoo", 19 s


# --- shape --------------------------------------------------------------------

def test_ydl_opts_mp4_only_720p_cap():
    fmt = YDL_OPTS["format"]
    assert "ext=mp4" in fmt
    assert "height<=720" in fmt
    # no webm: Telegram demotes webm videos to plain documents
    assert "webm" not in fmt


def test_ydl_opts_outtmpl_joins_the_download_dir():
    # os.path.join, not string concatenation: a .env path without the
    # trailing slash (prod's) used to glue the dir name onto the file
    # name (`downloads/mp3sClose_….mp3`) and the >50 MB link pointed at
    # a path that did not exist on disk (incident 2026-12-11).
    assert YDL_OPTS["outtmpl"] == os.path.join(
        DOWNLOAD_VIDEO_PATH, "%(title)s.%(ext)s")
    assert os.path.normpath(os.path.dirname(YDL_OPTS["outtmpl"])) == \
        os.path.normpath(DOWNLOAD_VIDEO_PATH)


def test_ydl_opts_writethumbnail_and_cookies():
    assert YDL_OPTS["writethumbnail"] is True
    assert YDL_OPTS["cookiefile"] == YT_COOKIE_FILE
    assert os.path.isfile(YT_COOKIE_FILE), f"cookie file missing: {YT_COOKIE_FILE}"


def test_proxy_opts_empty_means_direct_egress(monkeypatch):
    import utils.youtube_dl as youtube_dl

    monkeypatch.setattr(youtube_dl, "YT_PROXY", "")
    assert youtube_dl.proxy_opts() == {}
    assert "proxy" not in youtube_dl.video_opts(720)
    assert "proxy" not in youtube_dl.audio_opts()


def test_proxy_opts_passed_to_every_youtube_flow(monkeypatch):
    # The VPS datacenter IP is bot-walled by YouTube: video, audio and the
    # per-video probe all have to leave through the same proxy.
    import utils.youtube_dl as youtube_dl

    monkeypatch.setattr(youtube_dl, "YT_PROXY", "http://127.0.0.1:45000")
    assert youtube_dl.proxy_opts() == {"proxy": "http://127.0.0.1:45000"}
    assert youtube_dl.video_opts(720)["proxy"] == "http://127.0.0.1:45000"
    assert youtube_dl.audio_opts()["proxy"] == "http://127.0.0.1:45000"


# --- JS runtime (EJS) -----------------------------------------------------------
# yt-dlp 2026 solves YouTube's player JS with an external runtime. The VPS
# keeps deno outside the service PATH, so the path is passed explicitly
# through YT_JS_RUNTIMES (incident 2026-12-10).

def test_js_runtime_opts_empty_means_ytdlp_default(monkeypatch):
    import utils.youtube_dl as youtube_dl

    monkeypatch.setattr(youtube_dl, "YT_JS_RUNTIMES", "")
    assert youtube_dl.js_runtime_opts() == {}
    assert "js_runtimes" not in youtube_dl.video_opts(720)
    assert "js_runtimes" not in youtube_dl.audio_opts()


def test_js_runtime_opts_parses_cli_form(monkeypatch):
    import utils.youtube_dl as youtube_dl

    monkeypatch.setattr(
        youtube_dl, "YT_JS_RUNTIMES",
        "deno:/home/navid/.local/bin/deno, node ",
    )
    expected = {"js_runtimes": {
        "deno": {"path": "/home/navid/.local/bin/deno"},
        "node": {},
    }}
    assert youtube_dl.js_runtime_opts() == expected
    assert youtube_dl.video_opts(720)["js_runtimes"] == expected["js_runtimes"]
    assert youtube_dl.audio_opts()["js_runtimes"] == expected["js_runtimes"]


# --- options.target mapping (WebApp v2 spec §4.3) -------------------------------
# The SPA sends a semantic label; this mapping is the server-side authority
# over yt-dlp's format grammar.

def test_targets_exactly_the_documented_set():
    assert set(TARGETS) == {
        "video_1080", "video_720", "video_480", "video_360",
        "audio_best", "default",
    }


def test_opts_for_target_video_heights():
    for target, height in (("video_1080", 1080), ("video_720", 720),
                           ("video_480", 480), ("video_360", 360)):
        fmt = opts_for_target(target)["format"]
        assert f"height<={height}" in fmt, target
        assert "ext=mp4" in fmt  # mp4 only, every video target


def test_opts_for_target_audio_best():
    fmt = opts_for_target("audio_best")["format"]
    # m4a first (Telegram sendAudio plays it natively), any audio fallback
    assert fmt == "bestaudio[ext=m4a]/bestaudio"
    assert opts_for_target("audio_best") == audio_opts()


def test_opts_for_target_default_is_v1_behavior():
    # default == the v1 app behavior: 720p mp4
    assert opts_for_target("default") == YDL_OPTS
    assert opts_for_target(None) == YDL_OPTS  # no options at all


def test_opts_for_target_unknown_raises():
    with pytest.raises(KeyError):
        opts_for_target("video_4k")


# --- per-video options (probe-driven, spec §4.3 extension) ---------------------
# The SPA probes the video first and sends {mode, height, subtitles};
# opts_for_options is the server-side authority mapping that to yt-dlp.

def test_opts_for_options_legacy_target_passthrough():
    from utils.youtube_dl import opts_for_options

    for target in ("video_1080", "audio_best", "default"):
        assert opts_for_options({"target": target}) == opts_for_target(target)


def test_opts_for_options_no_options_is_v1_default():
    from utils.youtube_dl import opts_for_options

    assert opts_for_options({}) == YDL_OPTS


def test_opts_for_options_video_height():
    from utils.youtube_dl import opts_for_options, video_opts

    o = opts_for_options({"mode": "video", "height": 480})
    assert o == video_opts(480)
    assert "height<=480" in o["format"]
    # no subtitle post-processing unless asked
    assert "postprocessors" not in o


def test_opts_for_options_video_height_defaults_to_720():
    from utils.youtube_dl import opts_for_options

    assert opts_for_options({"mode": "video"}) == YDL_OPTS


def test_opts_for_options_audio_mode():
    from utils.youtube_dl import opts_for_options

    o = opts_for_options({"mode": "audio"})
    assert o == audio_opts()
    # a stray height/subtitles never leaks into the audio pipeline
    assert "height" not in o["format"]


def test_opts_for_options_video_with_subtitles():
    from utils.youtube_dl import opts_for_options

    o = opts_for_options({"mode": "video", "height": 720, "subtitles": True})
    assert o["writesubtitles"] is True
    assert o["writeautomaticsub"] is True
    assert o["subtitleslangs"] == ["en"]  # conservative default, refined at download
    pp_keys = [pp["key"] for pp in o["postprocessors"]]
    assert "FFmpegEmbedSubtitles" in pp_keys


def test_subtitles_opts_for_prefers_english_and_manual():
    from utils.youtube_dl import subtitles_opts_for

    info = {
        "subtitles": {"de": {}, "en": {}},
        "automatic_captions": {"en": {}, "en-orig": {}, "fr": {}},
    }
    assert subtitles_opts_for(info)[0] == "en"
    # manual langs come before auto-only ones; -orig variants are dropped
    assert subtitles_opts_for(info) == ["en", "de", "fr"]


def test_subtitles_opts_for_auto_only_and_cap():
    from utils.youtube_dl import subtitles_opts_for

    info = {"subtitles": {}, "automatic_captions": {"ja": {}, "ko": {}, "es": {}}}
    assert subtitles_opts_for(info) == ["es", "ja", "ko"]  # alphabetical, capped at 3
    info2 = {"subtitles": {}, "automatic_captions": {"a": {}, "b": {}, "c": {}, "d": {}}}
    assert len(subtitles_opts_for(info2)) == 3


def test_subtitles_opts_for_none_available():
    from utils.youtube_dl import subtitles_opts_for

    assert subtitles_opts_for({"subtitles": {}, "automatic_captions": {}}) == []
    assert subtitles_opts_for({}) == []


def test_subs_opts_shape():
    from utils.youtube_dl import subs_opts

    o = subs_opts(["en", "de"])
    assert o["subtitleslangs"] == ["en", "de"]
    assert o["subtitlesformat"] == "vtt/best"
    assert o["postprocessors"] == [{"key": "FFmpegEmbedSubtitles"}]


# --- live -----------------------------------------------------------------------

@pytest.fixture
def proxy_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:10808")
    monkeypatch.setenv("NO_PROXY", "localhost,127.0.0.1")
    monkeypatch.setenv("no_proxy", "localhost,127.0.0.1")


@pytest.mark.live
def test_live_youtube_video_download(proxy_env, tmp_path):
    from yt_dlp import YoutubeDL
    from utils.helpers import prepare_cover

    with YoutubeDL(YDL_OPTS) as ydl:
        info = ydl.extract_info(VIDEO_URL, download=False)
        assert info.get("title")
        ydl.download([VIDEO_URL])
        filename = ydl.prepare_filename(info)

    created = [filename]
    try:
        assert os.path.isfile(filename), filename
        assert filename.endswith(".mp4")
        assert os.path.getsize(filename) > 50_000
        # duration via mutagen (the moviepy replacement)
        duration = int(MutagenFile(filename).info.length)
        assert 15 < duration < 30
        # the web thumbnail written next to the video must become a cover
        base = os.path.splitext(filename)[0]
        for ext in (".jpg", ".jpeg", ".webp", ".png"):
            if os.path.isfile(base + ext):
                created.append(base + ext)
        cover = prepare_cover(filename)
        assert cover is not None
        assert cover.input_file_content[:2] == b"\xff\xd8"
        assert len(cover.input_file_content) <= 190_000
    finally:
        for p in created:
            if os.path.isfile(p):
                os.remove(p)


@pytest.mark.live
def test_live_youtube_mp3_download(proxy_env):
    import bot.handlers.youtube.mp3 as mp3mod
    from yt_dlp import YoutubeDL
    from pydub import AudioSegment

    with YoutubeDL(mp3mod.ydl_opts) as ydl:
        ydl.extract_info(VIDEO_URL, download=False)
        ydl.download([VIDEO_URL])
        filename = ydl.prepare_filename(
            {"title": "Me at the zoo", "ext": "mp3"}
        )

    candidates = {filename}
    # FFmpegExtractAudio may name the final file via the processed ext
    candidates |= set(
        glob.glob(DOWNLOAD_MP3_PATH + "Me*the*zoo*")
    )
    found = [p for p in candidates if os.path.isfile(p)]
    try:
        assert found, f"no mp3 found among {candidates}"
        mp3_path = found[0]
        audio = AudioSegment.from_file(mp3_path, format="mp3")
        assert len(audio) > 10_000  # >10 s of audio, in ms
    finally:
        for p in candidates:
            if os.path.isfile(p):
                os.remove(p)

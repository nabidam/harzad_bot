"""#6 web.app job lifecycle — create/poll/file Range matrix.

The downloader is stubbed (conftest `web_app`); a real download is covered
by the live tests in tests/test_11_ydl_opts.py.
"""
import asyncio
import os
import time

import pytest
from aiohttp.test_utils import TestClient, TestServer

import web.app as webapp
from tests.conftest import make_init_data, user_params

URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"


@pytest.fixture
async def client(web_app):
    app, fake_bot = web_app
    c = TestClient(TestServer(app))
    await c.start_server()
    yield c, fake_bot, app
    await c.close()


async def create_job(client, url=URL, init_data=None, extra=None):
    payload = {"url": url, **(extra or {})}
    if init_data is not None:
        payload["initData"] = init_data
    return await client.post("/api/jobs", json=payload)


async def wait_for_state(client, job_id, states, timeout=10.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = await client.get(f"/api/jobs/{job_id}")
        assert r.status == 200
        body = await r.json()
        if body["state"] in states:
            return body
        await asyncio.sleep(0.02)
    raise AssertionError(f"job {job_id} never reached {states}")


# --- create -----------------------------------------------------------------

async def test_anonymous_job_completes(client):
    c, bot, app = client
    r = await create_job(c)
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["title"] == "Test Video"
    assert body["file_name"] == "fake_video.mp4"
    assert body["file_url"] == f"https://app.test/api/jobs/{job_id}/file"
    assert body["error"] is None
    bot.send_video.assert_not_awaited()  # no chat delivery for anonymous


async def test_authenticated_job_delivers_to_chat(client):
    from types import SimpleNamespace

    c, bot, app = client
    # A real PTB message carries a str file_id; the AsyncMock's auto-attr
    # would not be JSON-serializable in the status response.
    bot.send_video.return_value = SimpleNamespace(
        video=SimpleNamespace(file_id="fid_test_123")
    )
    init = make_init_data(user_params(user_id=555000111))
    r = await create_job(c, init_data=init)
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    bot.send_video.assert_awaited_once()
    kwargs = bot.send_video.await_args.kwargs
    assert kwargs["chat_id"] == 555000111
    assert kwargs["supports_streaming"] is True
    assert kwargs["protect_content"] is False
    assert kwargs["duration"] == 42
    assert "Test Video" in kwargs["caption"]
    assert body["file_id"] == "fid_test_123"


async def test_over_50mb_skips_chat_delivery(client):
    c, bot, app = client
    app["_test_file_size"] = 50 * 1024 * 1024 + 1
    init = make_init_data(user_params(user_id=555000111))
    r = await create_job(c, init_data=init)
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["file_size_mb"] >= 50
    bot.send_video.assert_not_awaited()  # app-only delivery


async def test_invalid_url_400(client):
    c, _, _ = client
    r = await create_job(c, url="not a url")
    assert r.status == 400


async def test_forged_init_data_401(client):
    c, _, _ = client
    r = await create_job(c, init_data=make_init_data(user_params(), token="wrong:token"))
    assert r.status == 401


async def test_double_active_job_409(client, monkeypatch):
    c, _, _ = client
    real = webapp._ytdlp_run

    def slow(url, job=None):
        time.sleep(0.6)
        return real(url, job)

    monkeypatch.setattr(webapp, "_ytdlp_run", slow)
    r1 = await create_job(c)
    assert r1.status == 200
    await asyncio.sleep(0.1)  # let the first job start running
    r2 = await create_job(c)
    assert r2.status == 409
    body = await r2.json()
    assert "Already downloading" in body["error"]


async def test_joberror_surfaces_message(client, monkeypatch):
    c, _, _ = client

    def boom(url, job=None):
        raise webapp.JobError("Custom boom")

    monkeypatch.setattr(webapp, "_ytdlp_run", boom)
    r = await create_job(c)
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "error"
    assert body["error"] == "Custom boom"


async def test_unexpected_error_generic_message(client, monkeypatch):
    c, _, _ = client

    def boom(url, job=None):
        raise RuntimeError("traceback noise")

    monkeypatch.setattr(webapp, "_ytdlp_run", boom)
    r = await create_job(c)
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "error"
    # canonical Mini App failure copy (spec §12.3)
    assert body["error"] == "This download failed. Check the link or try again."


# --- status -------------------------------------------------------------------

async def test_status_unknown_job_404(client):
    c, _, _ = client
    r = await c.get("/api/jobs/doesnotexist")
    assert r.status == 404


async def test_status_shape(client):
    c, _, _ = client
    r = await create_job(c)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"done", "error"})
    r = await c.get(f"/api/jobs/{job_id}")
    body = await r.json()
    assert set(body) == {
        "id", "state", "title", "file_name", "file_size_mb", "file_url",
        "file_id", "error", "options",
    }
    assert body["id"] == job_id  # echoed so jobAlive can re-check liveness
    assert body["options"] == {}  # none requested -> empty, not null


# --- options.target (WebApp v2 spec §4.3) ----------------------------------------

async def test_job_options_echoed_in_status(client):
    c, _, _ = client
    r = await create_job(c, extra={"options": {"target": "video_1080"}})
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["options"] == {"target": "video_1080"}


@pytest.mark.parametrize("target", [
    "video_1080", "video_720", "video_480", "video_360", "audio_best",
    "default",
])
async def test_job_every_documented_target_accepted(client, target):
    c, _, _ = client
    r = await create_job(c, extra={"options": {"target": target}})
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["options"] == {"target": target}


async def test_job_options_without_target_echoes_empty(client):
    c, _, _ = client
    r = await create_job(c, extra={"options": {}})
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["options"] == {}


async def test_job_unknown_target_400(client):
    c, _, _ = client
    r = await create_job(c, extra={"options": {"target": "video_4k"}})
    assert r.status == 400
    assert "Unknown download option" in (await r.json())["error"]


@pytest.mark.parametrize("url", [
    "https://soundcloud.com/artist/track",
    "https://vimeo.com/123456",
])
async def test_job_target_on_non_youtube_400(client, url):
    c, _, _ = client
    r = await create_job(c, url=url, extra={"options": {"target": "video_720"}})
    assert r.status == 400
    assert "only available for YouTube" in (await r.json())["error"]


async def test_job_non_youtube_without_options_still_fine(client):
    c, _, _ = client
    r = await create_job(c, url="https://soundcloud.com/artist/track")
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["options"] == {}


@pytest.mark.parametrize("options", [
    "video_720",            # not an object
    {"target": 720},        # target not a string
    {"target": None, "x": 1},
    {"target": "video_720", "quality": "hi"},  # unknown option key
])
async def test_job_bad_options_shape_400(client, options):
    c, _, _ = client
    r = await create_job(c, extra={"options": options})
    assert r.status == 400
    error = (await r.json())["error"]
    assert isinstance(error, str) and error


# --- per-video options (probe-driven, spec §4.3 extension) ----------------------

async def test_job_per_video_video_option_accepted_and_echoed(client):
    c, _, _ = client
    r = await create_job(
        c, extra={"options": {"mode": "video", "height": 1080, "subtitles": True}}
    )
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    assert body["state"] == "done", body
    assert body["options"] == {"mode": "video", "height": 1080, "subtitles": True}


async def test_job_per_video_audio_option_normalized(client):
    c, _, _ = client
    r = await create_job(c, extra={"options": {"mode": "audio"}})
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    # audio mode: height dropped, subtitles forced off (normalized shape)
    assert body["options"] == {"mode": "audio", "height": None, "subtitles": False}


async def test_job_per_video_video_no_height_defaults_echoed(client):
    c, _, _ = client
    r = await create_job(c, extra={"options": {"mode": "video"}})
    assert r.status == 200
    job_id = (await r.json())["id"]
    body = await wait_for_state(c, job_id, {"done", "error"})
    # no height sent -> server keeps it None; download falls back to 720
    assert body["options"] == {"mode": "video", "height": None, "subtitles": False}


@pytest.mark.parametrize("options", [
    {"mode": "webm"},                       # unknown mode
    {"mode": "video", "height": 500},       # height not a documented tier
    {"mode": "video", "height": "720"},     # height not an int
    {"mode": "video", "height": True},      # bool is not an int tier
    {"mode": "audio", "height": 720},       # height only means something for video
    {"mode": "audio", "subtitles": True},   # subtitles only for video
    {"target": "video_720", "mode": "audio"},  # legacy + per-video mixed
    {"mode": "video", "extra": 1},          # unknown option key
])
async def test_job_per_video_bad_option_400(client, options):
    c, _, _ = client
    r = await create_job(c, extra={"options": options})
    assert r.status == 400
    assert (await r.json())["error"]


@pytest.mark.parametrize("url", [
    "https://soundcloud.com/artist/track",
    "https://vimeo.com/123456",
])
async def test_job_per_video_on_non_youtube_400(client, url):
    c, _, _ = client
    r = await create_job(c, url=url, extra={"options": {"mode": "video", "height": 720}})
    assert r.status == 400
    assert "only available for YouTube" in (await r.json())["error"]


# --- probe endpoint (per-video options discovery) ------------------------------

@pytest.fixture
def probe_stub(monkeypatch):
    """Replace the yt-dlp probe with a canned capability dict."""
    import web.app as webapp

    canned = {
        "title": "Test Video",
        "duration": 42,
        "thumbnail": "http://t/x.jpg",
        "video_heights": [720, 480, 360],
        "audio": True,
        "subtitles": ["en"],
    }
    monkeypatch.setattr(webapp, "probe_youtube", lambda url: canned)
    return canned


async def test_probe_returns_capabilities(client, probe_stub):
    c, _, _ = client
    r = await c.post("/api/jobs/probe", json={"url": URL})
    assert r.status == 200
    body = await r.json()
    assert body == probe_stub


async def test_probe_rejects_non_youtube(client, probe_stub):
    c, _, _ = client
    r = await c.post("/api/jobs/probe", json={"url": "https://soundcloud.com/x"})
    assert r.status == 400
    assert "only available for YouTube" in (await r.json())["error"]


async def test_probe_rejects_bad_url(client, probe_stub):
    c, _, _ = client
    r = await c.post("/api/jobs/probe", json={"url": "not a url"})
    assert r.status == 400


async def test_probe_maps_value_error_to_400(client, monkeypatch):
    c, _, _ = client
    import web.app as webapp

    def boom(url):
        raise ValueError("Could not fetch that link. Check it and try again.")

    monkeypatch.setattr(webapp, "probe_youtube", boom)
    r = await c.post("/api/jobs/probe", json={"url": URL})
    assert r.status == 400
    assert "Could not fetch that link" in (await r.json())["error"]


async def test_probe_maps_crash_to_502(client, monkeypatch):
    c, _, _ = client
    import web.app as webapp

    def boom(url):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(webapp, "probe_youtube", boom)
    r = await c.post("/api/jobs/probe", json={"url": URL})
    assert r.status == 502


# --- file download (Range matrix) ----------------------------------------------

async def test_file_download_full_and_ranges(client):
    c, _, _ = client
    r = await create_job(c)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"done"})
    size = 1024
    path = f"/api/jobs/{job_id}/file"

    # Full download
    r = await c.get(path)
    assert r.status == 200
    data = await r.read()
    assert data == b"0" * size
    assert r.headers["Content-Length"] == str(size)
    assert r.headers["Accept-Ranges"] == "bytes"
    assert r.headers["Content-Disposition"] == 'attachment; filename="fake_video.mp4"'
    assert r.headers["Access-Control-Allow-Origin"] == "https://web.telegram.org"
    assert r.headers["Content-Type"] == "video/mp4"

    # Partial range
    r = await c.get(path, headers={"Range": "bytes=100-199"})
    assert r.status == 206
    data = await r.read()
    assert len(data) == 100
    assert r.headers["Content-Range"] == f"bytes 100-199/{size}"

    # Open-ended range
    r = await c.get(path, headers={"Range": "bytes=100-"})
    assert r.status == 206
    data = await r.read()
    assert len(data) == size - 100
    assert r.headers["Content-Range"] == f"bytes 100-{size - 1}/{size}"

    # Suffix range (last N bytes)
    r = await c.get(path, headers={"Range": "bytes=-100"})
    assert r.status == 206
    data = await r.read()
    assert len(data) == 100
    assert r.headers["Content-Range"] == f"bytes {size - 100}-{size - 1}/{size}"

    # Unsatisfiable range
    r = await c.get(path, headers={"Range": f"bytes={size + 1}-"})
    assert r.status == 416
    assert r.headers["Content-Range"] == f"bytes */{size}"


async def test_file_unknown_job_404(client):
    c, _, _ = client
    r = await c.get("/api/jobs/nope/file")
    assert r.status == 404


async def test_file_not_done_404(client):
    c, _, _ = client
    r = await c.get(f"/api/jobs/{'x' * 32}/file")
    assert r.status == 404


# --- public /downloads (the >50 MB fallback links) ------------------------------

async def test_downloads_route_serves_the_tree_with_ranges(client, tmp_path,
                                                           monkeypatch):
    c, _, _ = client
    root = tmp_path / "downloads"
    (root / "mp3s").mkdir(parents=True)
    payload = b"0123456789" * 100
    (root / "mp3s" / "My Clip.mp3").write_bytes(payload)
    monkeypatch.setattr(webapp, "HOST_ROOT", str(root))

    r = await c.get("/downloads/mp3s/My%20Clip.mp3")
    assert r.status == 200
    assert await r.read() == payload
    assert r.headers["Content-Type"] == "audio/mpeg"
    assert r.headers["Content-Disposition"] == (
        'attachment; filename="My Clip.mp3"')
    assert r.headers["Accept-Ranges"] == "bytes"

    r = await c.get("/downloads/mp3s/My%20Clip.mp3",
                    headers={"Range": "bytes=10-19"})
    assert r.status == 206
    assert await r.read() == payload[10:20]
    assert r.headers["Content-Range"] == f"bytes 10-19/{len(payload)}"


async def test_downloads_route_rejects_traversal_and_missing(client, tmp_path,
                                                             monkeypatch):
    c, _, _ = client
    root = tmp_path / "downloads"
    root.mkdir()
    (tmp_path / "outside.txt").write_text("secret")
    monkeypatch.setattr(webapp, "HOST_ROOT", str(root))

    for url in ("/downloads/..%2Foutside.txt",
                "/downloads/%2E%2E/outside.txt",
                "/downloads/mp3s/nope.mp3"):
        r = await c.get(url)
        assert r.status == 404, url



# --- pruning --------------------------------------------------------------------

def test_prune_jobs_drops_only_stale_finished():
    now = time.time()
    jobs = {
        "old-done": {"state": "done", "created": now - 2 * 86400},
        "fresh-done": {"state": "done", "created": now - 3600},
        "old-error": {"state": "error", "created": now - 2 * 86400},
        "active": {"state": "extracting", "created": now - 2 * 86400},
    }
    webapp._prune_jobs(jobs)
    assert set(jobs) == {"fresh-done", "active"}


# --- cancel ---------------------------------------------------------------------

def _cancellable_downloader(monkeypatch, webapp_module=webapp):
    """A downloader that behaves like the real one: it runs until the
    cancellation flag is set, then aborts the way a progress hook does."""
    def cancellable(url, job=None):
        job["state"] = "downloading"
        for _ in range(500):
            if job.get("cancel_requested"):
                raise webapp_module.JobCancelled()
            time.sleep(0.01)
        raise AssertionError("job was never cancelled")
    monkeypatch.setattr(webapp, "_ytdlp_run", cancellable)


async def test_cancel_aborts_running_job(client, monkeypatch):
    c, _, _ = client
    _cancellable_downloader(monkeypatch)
    r = await create_job(c)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"downloading"})

    rc = await c.post(f"/api/jobs/{job_id}/cancel", json={})
    assert rc.status == 200
    assert (await rc.json())["cancelling"] is True

    body = await wait_for_state(c, job_id, {"cancelled"})
    assert body["state"] == "cancelled"
    assert body["error"] is None  # a cancellation is not a failure


async def test_cancelled_job_frees_the_active_slot(client, monkeypatch):
    c, _, _ = client
    real = webapp._ytdlp_run
    _cancellable_downloader(monkeypatch)
    r = await create_job(c)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"downloading"})
    await c.post(f"/api/jobs/{job_id}/cancel", json={})
    await wait_for_state(c, job_id, {"cancelled"})

    # the 409 guard counts only live jobs — a cancelled one must not block
    monkeypatch.setattr(webapp, "_ytdlp_run", real)
    r2 = await create_job(c)
    assert r2.status == 200
    await wait_for_state(c, (await r2.json())["id"], {"done", "error"})


async def test_cancel_unknown_job_404(client):
    c, _, _ = client
    r = await c.post("/api/jobs/doesnotexist/cancel", json={})
    assert r.status == 404


async def test_cancel_finished_job_409(client):
    c, _, _ = client
    r = await create_job(c)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"done", "error"})
    rc = await c.post(f"/api/jobs/{job_id}/cancel", json={})
    assert rc.status == 409
    assert (await rc.json())["state"] in ("done", "error")


async def test_cancel_other_users_job_forbidden(client, monkeypatch):
    c, _, _ = client
    _cancellable_downloader(monkeypatch)
    owner = make_init_data(user_params(user_id=555000111))
    other = make_init_data(user_params(user_id=555000222))
    r = await create_job(c, init_data=owner)
    job_id = (await r.json())["id"]
    await wait_for_state(c, job_id, {"downloading"})

    # no initData: the job is not anonymous, so it must not be cancellable
    r_anon = await c.post(f"/api/jobs/{job_id}/cancel", json={})
    assert r_anon.status == 403
    # someone else's initData: forbidden
    r_other = await c.post(f"/api/jobs/{job_id}/cancel", json={"initData": other})
    assert r_other.status == 403
    # the owner can still cancel
    r_owner = await c.post(f"/api/jobs/{job_id}/cancel", json={"initData": owner})
    assert r_owner.status == 200
    await wait_for_state(c, job_id, {"cancelled"})


def test_stale_cancelled_job_is_pruned():
    now = time.time()
    jobs = {"old-cancelled": {"state": "cancelled", "created": now - 2 * 86400}}
    webapp._prune_jobs(jobs)
    assert jobs == {}


def test_ytdlp_run_progress_hook_aborts_on_cancel(monkeypatch):
    """The real downloader aborts at the next progress hook, not at the
    end of the transfer."""
    import sys
    import types

    seen = {}

    def make_fake(job):
        class FakeYDL:
            def __init__(self, opts):
                seen["opts"] = opts
                self.params = {}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def extract_info(self, url, download=False):
                return {"title": "x", "id": "1"}

            def download(self, urls):
                # the user taps Cancel while the transfer is running
                job["cancel_requested"] = True
                for hook in seen["opts"].get("progress_hooks", []):
                    hook({"status": "downloading"})
                raise AssertionError("progress hook did not abort")

            def prepare_filename(self, info):
                return "/tmp/never-written.mp4"

        return types.SimpleNamespace(
            YoutubeDL=FakeYDL,
            utils=types.SimpleNamespace(DownloadError=Exception),
        )

    job = {"cancel_requested": False, "options": {}}
    monkeypatch.setitem(sys.modules, "yt_dlp", make_fake(job))
    with pytest.raises(webapp.JobCancelled):
        webapp._ytdlp_run(URL, job)

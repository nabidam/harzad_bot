# 003-twitter-gifs — X/Twitter GIF packs in chat

## 1. Goal & kernel journey

**Core promise:** Paste an X/Twitter GIF link, get the silent animation back as a Telegram GIF, file it into a named pack with one tap, and later ask for that pack to be sent back in chat.

**Kernel features:** link detection + GIF download, silent-media classification, Telegram animation delivery, named pack filing, pack listing/sending.

**Kernel journey:**

- **KJ1** — In a private chat, paste `https://x.com/shinya_dono/status/2130713851201011792`. One status message appears, then the GIF arrives as an animation with existing-pack buttons and **+ New pack**.
- **KJ2** — Tap **+ New pack**, send `A`: the GIF is filed in A, its row shows `✓ A`, and `/gifs` lists `A · 1`. (Naming works before `/start` too: the group-1 fallback owns the typed name, see §6.)
- **KJ3** — Paste `https://x.com/my0oh7/status/2131049275282923904`: the bot says the tweet has no GIF; nothing is sent and no row is written.
- **KJ4** — Paste another GIF and tap `A`: A becomes `A · 2`. Pasting the first link again does not create a duplicate row.
- **KJ5** — `/gifs` → A → Send delivers the newest 10 as animations with a **Send next 10** button only while more remain; Remove drops one.
- **KJ6** — Rename A to B, delete B after a count confirmation, then restart the bot: `/gifs` still lists the remaining packs, and pack buttons on old GIF messages still file them.

## 2. Scope

**In**

- `x.com` / `twitter.com` status URLs route through the universal dispatcher from every input mode and before `/start`, with the existing one-task/one-status-message model.
- Tweet resolution through X's public syndication endpoint; download the tweet's MP4 variants; classify locally with `ffprobe`: **no audio stream = GIF**. Audio videos, photos, and text-only tweets are not GIFs.
- Deliver the MP4 as a Telegram animation (`send_animation`), author in the escaped caption, no local file kept after Telegram accepts it, no `.gif` re-encoding.
- Named packs, one pack per GIF, created from the GIF's own buttons; move between packs; **Unsorted** for downloaded GIFs never filed.
- `/gifs`: pack list with counts, pack detail, send in batches of 10 with Next, rename, delete with confirmation, remove a GIF.
- Home keyboard entry `🎞 GIF packs` (`gif:menu`) reaches the pack list from `/start` in one tap; Back returns Home.
- Duplicate protection: one row per `(user, tweet, media index)`; a repeat link re-sends the stored Telegram `file_id` instead of uploading.
- Private-chat pack management; group links download the GIF but never save it and never render pack names.

**Out**

- X videos with sound (rejected by the silent-media rule), photo tweets, text-only tweets.
- `.gif` re-encoding, local media storage, pack export/import, shared/public packs, covers, in-pack search, web/Mini App surfaces, auto-packing.
- One GIF in several packs, pack ordering controls, bulk delete.

**Backlog options with cost:** multi-pack membership — join table + picker (medium); GIF re-encode — ffmpeg palette pass (small, lossy); pack covers + Mini App browser — new page + API (large); auto-file by hashtag/author — rules UI (medium).

## 3. Requirements

| ID | Requirement | Acceptance example |
|---|---|---|
| R1 | X/Twitter status URLs route to the GIF flow from any state and before `/start`; other URLs unchanged. | `detect_media("https://x.com/shinya_dono/status/2130713851201011792") == "twitter"`; `twitter.com`, `/i/web/status/<id>`, `/statuses/<id>` and `?s=20` forms match; `https://google.com` → `None`; pasting in `HOME_STATE` or `AI_CHAT_STATE` creates one `twitter_gif` task and leaves the state unchanged. |
| R2 | Only tweet media with an MP4 variant and no audio stream is a GIF; everything else gets a card and no row. | Supplied GIF tweet → one `send_animation`; supplied text tweet → no-GIF card, zero sends/rows; an audio video → no-GIF card; a photo tweet → no-GIF card; two silent media → two animations. |
| R3 | Delivery is an animation with dimensions/duration, escaped author caption, and pack buttons; staging is deleted. | `send_animation(duration=2, width=358, height=438, parse_mode="HTML")`; caption contains `@shinya_dono` and no media URL; no `twgif-*` file survives; markup is set by `edit_message_reply_markup` with `gif:` buttons. |
| R4 | The download is one registered task with status, cancel, and Retry; its worker is attachable so tests await it. | Pasting returns before the media download; `/tasks` shows `twitter_gif`; `await task.worker` yields the finished task; cancelling between two media stops after the first; Retry replays the URL as a new task. |
| R5 | The same tweet GIF is stored once per user; a repeat link reuses the Telegram file without re-downloading. | Two downloads → one row for `(tg_id, tweet_id, 0)`; the second run calls no media download and `send_animation` receives the stored `file_id` string, not a file object; the row's message ref is updated; a filed GIF keeps its pack. |
| R6 | A GIF offers existing packs plus **+ New pack**; naming a pack files the GIF and it appears in `/gifs`. | `gif:n:<gif_id>` enters `GIF_PACK_NAME_STATE` (or the group-1 fallback); text `A` creates A, sets `pack_id`, reads `Saved to A`, and `/gifs` shows `A · 1`; empty, 41-character, and duplicate names show an error and stay in the prompt; the same works for a user who never sent `/start`. |
| R7 | Tapping a pack files or moves the GIF; one pack per GIF; buttons are durable, owner-checked, private. | At most six packs plus New/More; A then B leaves `pack_id=B` and A's count unchanged; tapping the current pack toasts; foreign and group taps change nothing; payloads carry numeric IDs and work after restart. |
| R8 | `/gifs` lists packs with counts, **Unsorted** only when non-empty, and pages when many packs exist; groups never see packs. | Two packs show `A · 2`, `B · 1`; Unsorted absent at zero and `Unsorted · 3` at three; 10 packs render 8, `gif:pl:2` shows the rest; empty state when none; in a group the handler's first check is chat type and the answer is one private-only line with `reply_markup is None`. |
| R9 | A pack sends 10 newest GIFs at a time, each with Remove, and offers Next only while more remain. | 12-GIF pack: one tap sends the 10 newest animations, the summary carries `gif:s:<pack>:<last gif id>`; tapping it sends the remaining 2 and the new summary has no Next; a stale Next answers "No more GIFs" + Back; an empty pack answers its empty card and sends nothing; a second tap while sending toasts busy and sends nothing. |
| R10 | A pack can be renamed in a typed state; names are 1–40 chars, case-insensitively unique per user. | `gif:r:<id>` prompts; `B` renames A everywhere; `a` while `A` exists shows "You already have a pack named A." and stays; `/cancel` and ✖ exit without renaming. |
| R11 | Deleting a pack requires a confirmation naming its count and removes the pack and its rows. | `gif:d:<id>` shows `Delete A and its 2 GIFs?`; `gif:dc:<id>` deletes pack + both rows; Cancel leaves both; foreign/group confirms delete nothing. |
| R12 | A GIF can be removed from a pack from the animation; later sends exclude it. | `gif:x:<gif_id>` deletes the row, toasts, and removes that button; the next send has one fewer animation; the old button toasts "no longer saved"; the pack's `updated_on` moves. |
| R13 | User data is isolated and hostile input is rejected at the boundary. | Every cruds call takes `tg_id`; pack-name `<b>` renders literally; a non-numeric status id never reaches the network; a media host outside the allowlist is refused; every generated callback is ≤64 bytes; no media URL appears in card text. |
| R14 | Size, probe, and stored-file failures are honest and never silent. | All media over `MAX_SEND_MB` → too-large card, zero sends, staging removed; every probe fails → "couldn't read this media"; one of two fails → one animation plus a summary stating 1 of 2; a rejected `file_id` triggers one re-fetch and updated `file_id`, and a second failure is counted, not retried forever. |
| R15 | A GIF link in a group delivers the animation but never saves or reveals pack data. | Group paste → one `send_animation` with `reply_markup is None`; no gif row; `gif:*` taps toast the private-only line and edit nothing. |
| R16 | Command menu, Home entry, Help, and copy deck are updated and pinned. | `set_my_commands` includes `gifs` ("Your saved Twitter GIF packs"); the Home keyboard carries `🎞 GIF packs` → `gif:menu`, a private tap renders the first `/gifs` page and Back returns Home, a group tap toasts private-only; Help contains "GIF packs" and "X (Twitter)"; every new string is a `GIF_*`/`BTN_GIF*` key in `utils/copy.py` and the test pins it literally. |

## 4. Active risk modules

### 4.1 External system — X syndication API and video CDN

**Wire contract** (verified live 2026-12-11 through the dev proxy `http://127.0.0.1:10808`):

| Call | Request | Fields used |
|---|---|---|
| Tweet | `GET {TWITTER_API_BASE}/tweet-result?id=<tweet_id>&lang=en&token=<token>`; `Accept: application/json`, `User-Agent: harzad-bot/1.0`; no auth; connect 10 s, read 20 s | `__typename == "Tweet"`, `id_str`, `user.screen_name`, `mediaDetails[]` |
| Media | `GET <mp4_url>` from `video_info.variants[]`; same proxy; read 60 s | MP4 bytes, streamed under a caller-supplied byte cap |

`TWITTER_API_BASE` defaults to `https://cdn.syndication.twimg.com`; `TWITTER_PROXY` defaults empty (this dev box sets `http://127.0.0.1:10808`). **A non-empty `token` query parameter is required**: the 2026-12-11 capture returns a bare `{}` (HTTP 200) with no token or an empty one, and the full tweet with `token=a`, `token=zzz`, and the canonical derived token alike — X does not validate the value, only its presence. The client sends the module constant `TWITTER_TOKEN = "a"`; the live canary catches it if X ever starts validating.

Consume a media item only when `video_info.variants` contains a `video/mp4` content type; the highest-bitrate MP4 wins. `TwMedia.width`/`height` come from `original_info`, `duration_ms` from `video_info.duration_millis`. `mediaDetails[].type` is not the GIF signal: the captured 2130713851201011792 says `type: "video"`, yet the highest variant (`358x438`, 64 KB) has one H.264 stream, `duration 2.9 s`, and no audio stream. The local audio probe is the classifier (R2); `duration_sec` is truncated to whole seconds (2). `probe_has_audio` shells out to `ffprobe -show_streams -of json` with `subprocess`, resolves the binary with `shutil.which`, and raises `ProbeError` when it cannot read the file.

**Failure semantics (captured):** HTTP 404 with an HTML body (deleted/unknown tweet) or `__typename != "Tweet"` → `TwNotFound` ("That tweet doesn't exist, or it's private."); HTTP 400 `{"error":"Bad request."}` or a non-numeric id → `TwInvalid` (validation, not a card); HTTP 200 with a bare `{}`, 429, 5xx, timeout, non-JSON, or a network error → `TwUnavailable` ("X isn't answering right now. Try again in a moment."); a media 403/404/410 or a stream that crosses `max_bytes` → that media is dropped and counted in the summary. Upstream bodies never reach the user; one request per call.

**Verified fake:** U1 commits trimmed captures under `tests/fixtures/twitter/` — `tweet_gif.json`, `tweet_text.json`, `tweet_audio.json`, `tweet_photo.json`, `tweet_multi.json`, plus two tiny MP4s (`silent.mp4`, `audio.mp4`, generated once with ffmpeg). `tests/test_32_twitter_gifs.py` serves them from an aiohttp test server, rewrites the captured media URLs to the server origin, and injects `TwitterClient(base=origin, media_hosts=("127.0.0.1",))`. Covers both supplied tweets, the 404 HTML body, the bare `{}`, an audio video, a photo tweet, and a multi-GIF tweet. The committed MP4s are real media, so the probe test needs no generation step and skips only when `ffprobe` is missing. One `@pytest.mark.live` canary calls the real endpoint with `TWITTER_PROXY`, excluded by `-m 'not live'`.

**Media allowlist:** the client accepts a media URL only when its host is in `media_hosts` (default `("video.twimg.com",)`) and its scheme is `https`; a host injected by tests (`127.0.0.1`) is the only `http` allowed. The client never fetches a user-supplied URL; it builds the API call from a validated numeric tweet id and takes media URLs only from the response. The byte cap arrives as a `download_media(..., max_bytes=)` argument from the handler, so `connectors/` never imports `bot/`.

### 4.2 Auth / user data — chat trust boundary

- **Boundaries:** Telegram update (user/chat/callback data), tweet URL, pack name, downloaded bytes.
- **AuthZ:** every `cruds/gifs.py` query takes `tg_id`; every callback resolves the row and checks `row.tg_id == effective_user.id`; pack callbacks also require `chat.type == "private"`. The `/gifs` handler checks chat type *before* formatting anything: a group gets the private-only line with no keyboard, a private chat gets the menu. Group downloads send without saving and without a pack keyboard.
- **Validation:** `parse_tweet_id` extracts `(?:/status|/statuses)/(\d{1,20})` and strips query/fragment; pack names are trimmed and internal whitespace runs collapsed to one space, 1–40 chars, no control characters, then escaped for HTML cards and used literally in buttons; callback ids are digits; the media allowlist and `max_bytes` are enforced while streaming. The DB's functional unique index is authoritative for name uniqueness: `create_pack`/`rename_pack` also catch `IntegrityError` (two tabs racing) and answer the duplicate-name card.
- **Secrets:** none added — the endpoint is public, the proxy is configuration, no media URL is logged or sent to the user.
- **Personal data:** pack names and gif metadata are per-user; never rendered in a group, never listed for another user, never used in a callback without an owner check.

### 4.3 Migration — two new tables

```
gif_packs(id BIGINT PK, tg_id INT NOT NULL, name VARCHAR(40) NOT NULL,
          created_on TIMESTAMP NOT NULL DEFAULT now(), updated_on TIMESTAMP NULL)
UNIQUE INDEX uq_gif_packs_tg_lower_name ON gif_packs (tg_id, lower(name))

gifs(id BIGINT PK, tg_id INT NOT NULL,
     pack_id BIGINT NULL REFERENCES gif_packs(id) ON DELETE CASCADE,
     tweet_id VARCHAR(20) NOT NULL, media_index INT NOT NULL DEFAULT 0,
     tweet_url TEXT NOT NULL, author VARCHAR(120) NOT NULL DEFAULT '',
     file_id TEXT NULL, width INT NULL, height INT NULL, duration_sec INT NULL,
     chat_id BIGINT NULL, message_id BIGINT NULL, added_on TIMESTAMP NOT NULL DEFAULT now())
UNIQUE (tg_id, tweet_id, media_index)
INDEX ix_gifs_tg_pack_added (tg_id, pack_id, id)
```

Upgrade creates `gif_packs` then `gifs`; downgrade checks `has_table` before dropping `gifs` then `gif_packs`; existing tables are untouched. The migration is `down_revision = "b3e5f7a9c1d2"` (the current head). Both `create_table` calls are guarded with `inspector.has_table(...)` (the repo convention: `scripts/ci_schema.py` builds the test schema with `create_all`, and an unguarded upgrade then hits `DuplicateTable`). The models declare both indexes so `create_all` builds them: `Index("uq_gif_packs_tg_lower_name", "tg_id", text("lower(name)"), unique=True)` — the exact `models/tag.py:24–28` / `models/playlist.py:24–29` shape, not `func.lower("name")`, which would bind a literal — and `Index("ix_gifs_tg_pack_added", "tg_id", "pack_id", "id")`. `migrations/env.py` imports the two models, and `scripts/ci_schema.py` does the same. Rehearsal (pre-merge, disposable DB): create `harzad_mig_rehearsal`; seed one track, playlist, and tag; `alembic upgrade head`; `downgrade -1`; `upgrade head`; assert the three seeded rows and both new tables exist; drop the DB. A seeded gif row is intentionally dropped by downgrade — new data owned by this migration, not existing data. Rollback is the down migration, never `git revert`.

## 5. Stack & dependencies

Unchanged: aiohttp, python-telegram-bot 22, SQLAlchemy/Alembic, Postgres. `ffmpeg`/`ffprobe` already come with the MP3 postprocessor; `probe_has_audio` calls the binary, no new Python package. No new service or credential. New settings: `TWITTER_API_BASE` (default `https://cdn.syndication.twimg.com`) and `TWITTER_PROXY` (default empty), documented in `.env.example`.

## 6. Units

Coverage: R1–R4, R6, R8 (menu, counts, Unsorted), R9 (first page + keyset Next), R13, R15 → U1; R5, R7, R8 (pack paging) → U2; R10–R12 → U3; R2 (multi-media), R9 (flood/busy), R14 → U4; R16 + verification → U5; R16 (Home entry) → U6.

### U1 — Walking skeleton: link → GIF → New pack → `/gifs` send

**Outcome:** A pasted X GIF link produces a status, then an animation with pack buttons; **+ New pack** asks for a name, files the GIF, and `/gifs` lists and re-sends that pack and the **Unsorted** bucket; a non-GIF tweet gets the honest card.

**Deps:** none. **Files:** `models/gif_pack.py`, `models/gif.py`, `migrations/versions/c4a1e8f2b9d7_twitter_gif_packs.py`, `migrations/env.py`, `scripts/ci_schema.py`, `connectors/twitter.py`, `cruds/gifs.py`, `bot/handlers/twitter/{__init__,download,packs}.py`, `bot/handlers/{dispatch,callbacks,tasks}.py`, `bot/conversations/main.py`, `utils/{link_detect,keyboards,copy,shared_handlers,progress,tasks}.py`, `utils/constants/{keyboards,states}.py`, `configurations/settings.py`, `.env.example`, `main.py`, `tests/test_32_twitter_gifs.py`, `tests/fixtures/twitter/*`.

**Interfaces produced:**

```python
# connectors/twitter.py
TWITTER_TOKEN = "a"
class TwError(Exception): status: int; message: str
class TwNotFound(TwError): status = 404
class TwInvalid(TwError): status = 400
class TwUnavailable(TwError): status = 502
class TwMediaTooLarge(TwError): ...      # per-media, counted

@dataclass(frozen=True)
class TwMedia:
    tweet_id: str; media_index: int; author: str; tweet_url: str
    mp4_url: str; width: int; height: int; duration_ms: int

class TwitterClient:
    def __init__(self, base=TWITTER_API_BASE, proxy="", timeout=None,
                 media_hosts=("video.twimg.com",)): ...
    async def fetch_media(self, tweet_id: str) -> list[TwMedia]: ...
    async def download_media(self, media: TwMedia, dest_dir: str, *,
                             max_bytes: int) -> str: ...
    async def close(self) -> None: ...

# bot/handlers/twitter/download.py
def parse_tweet_id(url: str) -> str | None: ...
class ProbeError(Exception): ...
def probe_has_audio(path: str) -> bool: ...
async def run_twitter_gif_download(update, context, url: str) -> None: ...
async def on_gif_name_text(update, context) -> int | None: ...     # state 8 only
async def on_gif_name_fallback(update, context) -> None: ...       # group 1: private + card, else no-op
async def on_gif_cancel_command(update, context) -> None: ...      # group 1: clear card if present
async def on_gif_link_handoff(update, context) -> int | None: ...  # clear card, dispatch, HOME_STATE

# cruds/gifs.py
# create_pack/find_pack/get_pack/list_packs/list_packs_with_counts/rename_pack/
# delete_pack -> (ok, removed_count), all filtered by tg_id.
# upsert_gif(...) merges only the fields it is given (file_id/pack_id/chat_id/
# message_id are never cleared by a re-send); get_gif/set_gif_pack/
# list_gifs(tg_id, pack_id|None, *, limit, before_id=0) ordered by id DESC +
# id < before_id (0 = no filter)/count_gifs/delete_gif.
```

**Task driver (async, not `run_media_flow`):** `run_twitter_gif_download` resolves the id, creates one registry task (`kind="twitter_gif"`, `input=url`, `retry_payload={"url": url}`), sends the status message with `task_cancel_keyboard`, then `worker = asyncio.create_task(_gif_task(...))` + `registry.attach(task.token, worker)` — the RadioJavan pattern (`bot/handlers/radiojavan.py:855–862`), which the plan's tests need because `run_media_flow` never attaches a worker and its worker is a blocking thread (wrong for the async `TwitterClient`; `spotify/download.py` is async but also does not attach). `_gif_task` keeps the status alive with `progress.status_ticker`, checks `task.cancel_event` before each media, streams each candidate under `MAX_SEND_MB` from `bot/handlers/youtube/flow.py`, probes, sends, and finishes via `registry.finish(..., note="sent")`. Staging files are removed in `finally`; all-media failures get the specific card, a partial failure a summary that states `N of M`.

Callback constants/patterns in `utils/constants/keyboards.py`, registered most-specific first in `callbacks._SHARED_SPECS`: `GIF_MENU_CALLBACK="gif:menu"`, `GIF_PACK_OPEN_PATTERN=r"^gif:p:(\d+)$"`, `GIF_SEND_PATTERN=r"^gif:s:(\d+):(\d+)$"` (pack id, `before_gif_id`; `0` = newest batch), `GIF_NEW_PATTERN=r"^gif:n:(\d+)$"`, `GIF_CANCEL_CALLBACK="gif:cx"`, plus the U2/U3 patterns. Pack id `0` means **Unsorted** at the callback boundary and maps to `pack_id=None` in the cruds (`gif:p:0`, `gif:s:0:<before_gif_id>`), so the bucket is fully usable before U2. `GIF_PACK_NAME_STATE=8`; `GIF_PACK_CARD_KEY="gif_pack_card"` stores `{kind:"new"|"rename", gif_id|pack_id, prompt:(chat_id,message_id)}` in `user_data`.

`main.py` creates `bot_data["tw_client"] = TwitterClient(base=settings.TWITTER_API_BASE, proxy=settings.TWITTER_PROXY or None)` in `__main__` beside `rj_client` (`main.py:431`) and closes it in `post_shutdown`; the download task resolves the probe with `bot_data.get("tw_probe") or probe_has_audio`, so tests inject `tw_probe` and never monkeypatch the module. `TASK_LABELS["twitter_gif"]="Downloading"`; Retry gains a `play_twitter(update, context, payload)` wrapper that calls `run_twitter_gif_download(update, context, payload["url"])` (`_retry_players` passes the payload dict). `main_conversation_handler` gains the `GIF_PACK_NAME_STATE` block: shared callbacks, a custom `/cancel` that clears the card and returns `HOME_STATE` (cancels naming, not a running task), `on_gif_link_handoff`, shared commands, and `on_gif_name_text` (state 8 answers the expired card + `HOME_STATE` when the card is gone). Both name handlers pop `GIF_PACK_CARD_KEY` on success. `/gifs` is a `shared_handlers` command that branches on chat type; `register_handlers` adds a guarded group-1 `CommandHandler("gifs", ...)` (same branch, so a private user without a conversation still gets the menu), a guarded group-1 `CommandHandler("cancel", on_gif_cancel_command)` (clears a pending card, silent otherwise), and — **after** the existing dispatcher, never instead of it — a guarded group-1 `MessageHandler(filters.TEXT & ~filters.COMMAND, on_gif_name_fallback)` that acts only for a private chat with a pending card and otherwise no-ops silently. The group-1 dispatcher stays first, wrapped as `MessageHandler(MediaUrlFilter(), guard(on_gif_link_handoff))` so a pasted link clears a pending card before downloading; the existing `tests/test_13_main.py` group-1 guard assertions still pass because they select the handler by filter and unwrap the guard.

**Criteria:** R1, R2, R3, R4, R6, R8 (menu/counts/Unsorted), R9 (first page + keyset Next), R13, R15. The kernel e2e test drives both supplied tweets through the real dispatcher/handlers with a fake bot and fake wire, awaiting `task.worker`; a 12-GIF pack test pins the 10-then-2 batches; a pre-`/start` paste + `+ New pack` + name test covers the group-1 path.

### U2 — Existing packs, moving, repeat links

**Outcome:** A GIF shows up to six existing packs with the current one checked; a tap files or moves it; a repeat link reuses the stored row and file without downloading.

**Deps:** U1. **Files:** `bot/handlers/twitter/{download,packs}.py`, `cruds/gifs.py`, `utils/{keyboards,copy}.py`, `tests/test_32_twitter_gifs.py`.

**Interfaces produced:** `keyboards.gif_pack_keyboard(gif_id, packs, current_pack_id, more)`; `GIF_ADD_PATTERN=r"^gif:a:(\d+):(\d+)$"`, `GIF_PACKS_PAGE_PATTERN=r"^gif:pl:(\d+)$"`, `GIF_PICK_PATTERN=r"^gif:k:(\d+):(\d+)$"` (gif id, picker page); `gif:a:<gif_id>:<pack_id>` where `pack_id=0` moves the GIF back to **Unsorted** (`pack_id=None`). The download looks up `(tg_id, tweet_id, media_index)` before fetching media and, when found with a `file_id`, re-sends that handle and refreshes `chat_id`/`message_id`; `upsert_gif` never clears a stored `file_id` or a filed `pack_id` when those arguments are absent. `on_gif_add` checks owner/private, updates membership, sets the pack's `updated_on`, and refreshes the original animation's markup from `chat_id`/`message_id`.

**Criteria:** R5, R7, R8 (pack paging), R13.

### U3 — Pack management

**Outcome:** `/gifs` pages packs; pack detail offers Send, Rename, Delete; rename validates and stays on error; delete confirms with the count and cascades; every sent GIF carries Remove.

**Deps:** U2. **Files:** `bot/handlers/twitter/packs.py`, `cruds/gifs.py`, `utils/{keyboards,copy}.py`, `tests/test_32_twitter_gifs.py`.

**Interfaces produced:** `GIF_RENAME_PATTERN=r"^gif:r:(\d+)$"`, `GIF_DELETE_PATTERN=r"^gif:d:(\d+)$"`, `GIF_DELETE_CONFIRM_PATTERN=r"^gif:dc:(\d+)$"`, `GIF_REMOVE_PATTERN=r"^gif:x:(\d+)$"`; `gif_pack_detail_keyboard`, `gif_remove_keyboard`, `gif_delete_confirm_keyboard`, `gif_name_prompt_keyboard`. One name state serves create and rename; `gif:r` in the group-1 fallback stores the same card and the group-1 text handler finishes it. `/cancel` (state-local), `gif:cx`, and `on_gif_link_handoff` clear `GIF_PACK_CARD_KEY`.

**Criteria:** R8 pack paging, R10, R11, R12.

### U4 — Batch delivery, resilience, edge media

**Outcome:** Sends are 10 per batch with an honest flood stop and per-user busy guard; a broken `file_id` is re-fetched once; oversized/unreadable media get honest cards or a counted summary; multiple silent media in one tweet each arrive.

**Deps:** U3. **Files:** `bot/handlers/twitter/{packs,download}.py`, `connectors/twitter.py`, `utils/{keyboards,copy}.py`, `tests/test_32_twitter_gifs.py`.

**Interfaces produced:** `GIF_BUSY_KEY="gif_sending"` (a `bot_data` set of user ids, cleared in `finally`); `GIF_BATCH_SIZE=10`; `_resend_gif(gif, chat_id)` tries `send_animation(animation=gif.file_id)`, and on a non-flood `TelegramError` calls `fetch_media`+`download_media` once, updates `file_id`, retries; `RetryAfter` stops the batch and reports its seconds; the summary carries `gif:s:<pack_id>:<last_sent_gif_id>` while older GIFs remain (keyset, so a removal mid-batch never skips one). The download loop counts every unusable media (`TwMediaTooLarge`, 403/404/410, `ProbeError`) and only turns the card into a whole-tweet failure when nothing was sendable.

**Criteria:** R2 multi-media, R9 flood/busy, R14.

### U5 — Copy, command menu, docs, verification

**Outcome:** Command and Help text are in place; the copy deck is pinned; the migration rehearsal is run; verify is green and the walkthrough runs.

**Deps:** U1–U4. **Files:** `utils/copy.py`, `main.py`, `tests/test_13_main.py`, `tests/test_32_twitter_gifs.py`, `CONVENTIONS.md`, `.env.example`.

**Criteria:** R16; the kernel e2e, trust-boundary, probe, live-canary, and migration-rehearsal checks below; one commit per unit with `[003-twitter-gifs/U<n>]`.

### U6 — Home entry to the GIF packs

**Outcome:** `/start` Home shows `🎞 GIF packs` beside RadioJavan; tapping it opens the pack list in place and Back returns Home.

**Deps:** U3. **Files:** `utils/{keyboards,copy}.py`, `tests/test_03_keyboards.py`, `tests/test_32_twitter_gifs.py`.

**Criteria:** R16 (Home entry): the exact-layout test pins the row and callback, a private `gif:menu` tap renders the first `/gifs` page, a group tap answers the private-only toast, and the button label is a literal pin.

## 7. Verification contract

```
uv run pytest -q
uv run python scripts/ci_schema.py
# migration rehearsal on a disposable DB, per §4.3
```

- **Kernel e2e:** `tests/test_32_twitter_gifs.py` drives the real dispatcher, download task, packs handlers, conversation wiring, Postgres test DB, fake syndication/media server, fake bot, and injected `tw_probe`: private link → status → animation + buttons → New pack → name A → `/gifs` shows A · 1 → Send → animation returns; second tweet → no-GIF card; repeat link → one row, no second media GET, `file_id` re-send; restart simulation → numeric pack buttons still file; pre-`/start` paste + New pack + name works through the group-1 path.
- **Trust boundary:** foreign/group taps change nothing; group `/gifs` is one line with no keyboard; a private user without a conversation gets the real menu from the group-1 command; `<b>` renders literally; callbacks ≤64 bytes; a non-`video.twimg.com` URL is refused.
- **Batch paging:** a 12-GIF pack sends 10 then 2 with keyset ids; removing one GIF after the first batch never skips or repeats one in the next; a stale Next answers "No more GIFs".
- **Home entry:** `home_keyboard` carries `🎞 GIF packs → gif:menu` in the RadioJavan row; a private tap renders the first `/gifs` page in place, Back returns Home, and a group tap answers the private-only line.
- **Name state:** empty, 41-character, duplicate, and race (`IntegrityError`) names each answer an error and stay in the prompt; `/cancel`, ✖, and a pasted link all clear `GIF_PACK_CARD_KEY` and return to `HOME_STATE`; a missing card answers the expired card only inside state 8; in group 1 ordinary text with no card is silent, a group text never completes a private prompt, and `/cancel` clears a pending card.
- **Group-1 ordering:** a pasted link still reaches `dispatch.handle_link` (cleared card first), and plain text never shadows the dispatcher.
- **Probe:** committed `silent.mp4` → `probe_has_audio` false; `audio.mp4` → true; a missing `ffprobe` answers `ProbeError` (skip when the binary is absent).
- **Live canary:** `@pytest.mark.live` fetches tweet 2130713851201011792 with `token` through `TWITTER_PROXY` and asserts one MP4; excluded by default.
- **Migration rehearsal:** the §4.3 disposable-DB sequence (including `create_all` → `upgrade head` without `DuplicateTable`); result in the ledger, not PLAN.
- **Definition of done:** verify green, behavior demonstrated by the e2e test or running app, one commit ending `[003-twitter-gifs/U<n>]`.

## 8. Walkthrough script

1. `/start`: Home shows `🎞 GIF packs`; tap it → pack list; Back → Home.
2. Private chat: paste the supplied GIF tweet → status → animation with **+ New pack**.
3. New pack → `A` → confirmation; row shows `✓ A`; `/gifs` lists `A · 1`.
4. Paste the supplied text tweet → "no GIF" card; no animation or row.
5. Paste the first link again → stored-file re-send; still one row.
6. Paste another GIF, tap `A` → `A · 2`.
7. `/gifs` → A → Send → two GIFs with Remove; remove one → `A · 1`.
8. Rename A to B; send B; delete B after the count confirmation; B disappears, old messages remain.
9. Group: paste a GIF link → animation with no buttons; a `gif:*` tap toasts private-only; group `/gifs` is one line.
10. Restart; `/gifs` lists the remaining pack; an old GIF's pack button still files.
11. Paste a sound video and a text-only tweet → each gets the honest not-a-GIF card.

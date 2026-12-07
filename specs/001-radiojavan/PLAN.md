# 001-radiojavan — RadioJavan in the Harzad Mini App

## 1. Goal & kernel journey

**Core promise (one sentence):** Let a Harzad user browse, search, play, and keep
RadioJavan's catalog without leaving the bot, and keep every kept track in My
music with one tap.

**Kernel features (the five without which this is pointless):** Discover browse
(featured/trending/popular), Search, in-app streaming playback, Save to
Telegram + My music, and Artist/public-playlist pages.

**Kernel journey** (one user story; every step exercised by the walking skeleton
or a later unit, and by the final walkthrough):

- **KJ1** — In Telegram the user runs `/radiojavan` and taps the Web App button;
  `https://<miniapp>/radiojavan` loads inside the Telegram WebView.
- **KJ2** — Trending songs render with covers, titles, and artists. The user taps
  "Sasy — Zakaria"; it plays in the existing mini player and the Now Playing
  sheet seeks.
- **KJ3** — The user searches "Sasy", opens the artist result, sees the artist's
  songs, and opens one.
- **KJ4** — The user opens a public playlist from the same search results, sees
  its full track list, and plays a track in order.
- **KJ5** — The user taps **Save** on a song; the song is delivered to their
  Telegram chat and appears in **My music → Latest** with a RadioJavan badge.
- **KJ6** — The user closes and reopens the app; the saved track still streams
  from My music, and `/radiojavan` still browses.

## 2. Scope

**In**

- A `RadioJavan` page at its own URL (`/radiojavan`), opened from a bot command
  and from a link inside the main Mini App.
- Anonymous browse and search; playback and Save require the Telegram session
  (initData). Catalog only: song feeds (featured/trending/popular), grouped
  search, song detail, artist pages, public playlist pages.
- In-app streaming of RadioJavan songs through a server Range proxy (mp3 `link`
  only), with proxied+cached covers.
- Save: download the mp3, deliver it to the owner's Telegram chat, record a
  library row with `source='radiojavan'`, delete the staging file.
- Saved RadioJavan rows behave like library rows: My music views, full playback,
  the 30s preview fallback, and "Get again" (RJ re-download branch).

**Out (named, not silently dropped)**

- RadioJavan login, likes, follows, account playlists (anonymous only this
  cycle; the client seams admit them later).
- Video and podcast browsing/playback (the API supports them; not this kernel).
- Client-side media caching, offline downloads, gapless playback, lyrics.
- A second accent hue on the RJ page — the Night Console tokens are the whole
  design language (DESIGN.md §7).
- Saving a *public playlist* in one action (track-by-track save only).

**Backlog options with cost**

- Source filter chips in My music (Spotify / RadioJavan) — small UI + query.
- RJ video/podcast tabs — one extra feed + detail route each.
- "Save whole playlist" — server batch job, rate-limit design.

## 3. Requirements

Each requirement has a falsifiable acceptance example. NFRs carry a budget and
the command that measures it.

| ID | Requirement | Acceptance example |
|---|---|---|
| R1 | Browse returns one page of a RadioJavan song feed. | `GET /api/rj/browse?feed=trending&page=1` returns 200, `items` non-empty, each item has string `id`, non-empty `title`, `artist`, `cover_url`, and the page's order matches the upstream array. |
| R2 | Search returns grouped songs, artists, and playlists. | `GET /api/rj/search?q=Sasy` returns `songs`, `artists`, `playlists` arrays; an artist row carries `name` and `photo`; a playlist row carries hash `id`, `title`, `count`. |
| R3 | A RadioJavan song streams in the app with seeking. | `GET /api/rj/stream/<id>?initData=<valid>` with `Range: bytes=1024-2047` returns 206, `Content-Range: bytes 1024-2047/<n>`, `Content-Type: audio/mpeg`, exactly 1024 bytes; a start offset ≥ size returns 416; both the proxy and Save use the row's mp3 `link` (never `hq_link`/`lq_link`); no media URL appears in any JSON response. |
| R4 | Save delivers the song to the owner's Telegram chat and records it in the library. | Authenticated `POST /api/rj/save {id}` reaches `{state:"done"}`; the fake bot receives one `send_audio` to that `user_id`; a library row `rj:<id>` with `source="radiojavan"` exists for that user and no other user. |
| R5 | An artist page lists that artist's songs. | `GET /api/rj/artist?name=Sasy` returns 200 with `name`, `photo` (nullable), and `songs` array; the UI renders the hero and the songs grid. |
| R6 | A public playlist page lists its tracks in order. | `GET /api/rj/playlist/6f0f971260b2` returns `title`, `count`, `items` in upstream order; an unknown id returns 404 `{error}`. |
| R7 | Hostile ids and inputs are rejected at the boundary. | `id=../../etc/passwd`, `id=123&url=http://evil`, `feed=../../x`, `page=0`, `page=99999`, `q` longer than 100 chars, and a 200-char artist name each return 400/404, never an upstream fetch of a client-supplied URL. |
| R8 | No RadioJavan media bytes survive a save. | After a finished save the staging directory contains no `rj-*` file; a test asserts the save job's file path is deleted in `finally`. |
| R9 | Saved state is visible and idempotent. | After a save, `GET /api/rj/song/<id>` returns `saved: true`; a second save re-delivers and does not create a duplicate library row (`UNIQUE(tg_id, track_key)`). |
| R10 | Saved RadioJavan rows play from My music and can be restored. | A library row `rj:<id>` with `file_id` streams through `/api/library/track/<key>/stream`; when `file_id` is absent, "Get again" re-fetches from RadioJavan and restores `file_id` (source-dispatched ladder). |
| R11 | Both entry points reach the page. | `/radiojavan` serves the SPA byte-identically to `web/static/index.html`; the bot `/radiojavan` command replies with a Web App button whose URL ends in `/radiojavan`; the main Mini App shows a "RadioJavan" link. |
| R12 | Every screen has loading, empty, and error states. | Feed loading shows six skeleton tiles; an empty feed shows a state box with Retry; an upstream 502 shows the canonical failure copy and Retry; search with no matches distinguishes "no results" from a blank query. |
| R13 | The page is usable by keyboard and screen reader. | Every tile/row is focusable with `aria-label`, Enter/Space activates, focus rings are visible, the toast is `aria-live="polite"`, and `prefers-reduced-motion` collapses entrances. |
| R14 | Upstream calls are bounded and fail honestly. | NFR: connect timeout 10s, read timeout 60s; a stalled upstream yields 504 within ~70s, not a hung request. Command: `uv run pytest -q tests/test_30_radiojavan.py -k timeout`. |
| R15 | The RJ page adds no new color system. | The diff of `web/frontend/src/styles.css` in this cycle introduces no new hex color outside the existing token variables; all new UI uses `var(--…)` tokens. |
| R16 | New user-facing copy is pinned. | `tests/test_30_radiojavan.py` pins the page title "RadioJavan", the feed labels, the Save labels, and the canonical failure line against the React source tree. |

## 4. Active risk modules

### 4.1 External system — RadioJavan API and media CDN

**Wire contract** (verified live 2026-12-07). Base `RJ_API_BASE` (default
`https://rj-deskcloud.com/api2`), optional `RJ_PROXY` (empty on production; the
dev box uses xray). Headers: `Accept: application/json`,
`User-Agent: harzad-miniapp/1.0`. Timeouts: connect 10s, read 60s. One request
retry only for a media URL that answers 403/410.

| Call | Query | Returns (rows used) |
|---|---|---|
| `GET /mp3s` | `url=mp3s&type=<trending\|featured\|popular>&page=N` | JSON array. Row keys: `id`, `song` (title), `artist`, `duration` (float s), `photo`, `thumbnail`, `link` (mp3), `hq_link` (m4a), `lq_link`, `permlink`, `share_link`. |
| `GET /search` | `query=<text>` | Object with `mp3s`, `artists`, `playlists`, `albums`, `videos`, `podcasts`. Playlist rows are `{name, playlist:{id,title,count,items_count,followers,…}}`; artist rows carry `name`, `query`, `photo`. |
| `GET /mp3` | `id=<numeric>` | Full song object (same keys plus `lyric`, `related`). |
| `GET /mp3_playlist_with_items` | `id=<hash>` | `{id,title,created_by,count,items_count,followers,items:[song…]}`; `items` is the complete, non-paginated list. |
| `GET /artist` | `query=<exact name>` | `{query,photo,background,followers,mp3s:[…],albums:[…],videos:[…],podcasts:[…],playlists:[…]}`. |
| media | — | `link` is `audio/mpeg`; `hq_link` is `audio/x-m4a`; both on `host2.rjmda-ircontent.app`, answer Range with 206 + `Content-Range`, send `Access-Control-Allow-Origin: *`, and omit `Accept-Ranges`. |

**Failure semantics:** upstream 404 (including RadioJavan's HTML 404 page) for a
detail call → our `404`; upstream 5xx, a non-array browse payload, or
`success:false` → `502 {error: "RadioJavan is unavailable right now. Try
again."}`; connect or read timeout → `504` (the client aborts at ~70s); a media
URL that 403/410s after a successful detail is re-resolved once, then `502`.
Never pass an upstream error body through to the client.

**Verified fake:** the base is resolved per app (`app["rj_base"]`, default
`RJ_API_BASE`) so each test instance points at its own aiohttp fake — module
settings are never re-imported. The fake serves captured shapes committed under
`tests/fixtures/rj/` from the 2026-12-07 live capture. One
`@pytest.mark.live` canary calls the real API and is excluded by default. The
reference doc's still-open items stay contained: media-URL expiry is handled by
the one-shot re-resolve; albums/videos/podcasts are out of scope, so their
unverified raw shapes are not consumed.

**Covers:** the client never hotlinks the RadioJavan CDN.
`GET /api/rj/cover/<id>` reads an in-memory `id → photo` map filled by
browse/search/detail (or resolves `/mp3?id` on a miss), then proxies + caches a
≤480px JPEG with the library's existing cover rules. Auth is optional (public
art); the id is validated; a dead CDN degrades to the SPA's letter tile.

**Normalized shapes (stated once; all units consume these).**

```
RjItem     { id:str, title:str, artist:str, album?:str|null,
             duration_sec?:number|null, cover_url?:str|null,
             permalink?:str|null, share_url?:str|null }
RjArtist   { name:str, photo?:str|null, followers?:number|null, songs:RjItem[] }
RjPlaylist { id:str, title:str, owner?:str|null, count?:number|null,
             followers?:number|null, cover_url?:str|null, items:RjItem[] }
RjSearch   { query:str, songs:RjItem[], artists:RjArtistLite[],
             playlists:RjPlaylistLite[] }
```

`:title` comes from `song`/`title`; `artist` from `artist`; `cover_url` from
`photo` then `thumbnail`; missing optionals stay `null` (never hidden).
`followers` arrives either as an int or as `{show, count, …}` — normalize to
the integer or `null`. Artist `photo` and `photo_thumb` are both accepted.

**Media URLs never reach the client.** The song/playlist JSON omits `link`,
`hq_link`, `lq_link`, `hls_link`; playback crosses the proxy below.

### 4.2 Auth / user data — trust boundary

- **Boundary:** the browser/Telegram client is untrusted. The server accepts
  only: numeric song id `^\d{1,12}$`, playlist id `^[0-9a-f]{6,32}$`, artist
  name `1..120` chars, query `1..100` chars, feed in
  `{featured,trending,popular}`, page `1..500`.
- **No SSRF:** the client never supplies a URL; the server builds every upstream
  request from the constants above. An id that fails the pattern is `400/404`
  before any network call.
- **AuthZ:** browse/search are anonymous (public catalog). `/api/rj/song/<id>`
  is anonymous-capable: with initData it returns `saved` for that user, without
  it `saved:false` (never a 401 and never another user's state).
  `/api/rj/cover/<id>` is optional-auth public art. `/api/rj/stream/*` and
  `/api/rj/save` require a valid initData (401 otherwise — the same
  `_auth_required` used by the library). Save always targets the verified
  `user["id"]`; a save job id is a uuid4 capability, the poll checks the owner,
  and the job entry is removed in the task's `finally` so a crash cannot block
  the next save.
- **Secrets:** none added (no RadioJavan credentials). The Telegram token stays
  server-side; RJ media URLs stay server-side.
- **Abuse:** one active save per user (`409`), job table pruned after an hour,
  request bodies capped at the app's existing 1 MB.
- **Personal data:** save mirrors the library's existing per-user isolation
  (`tg_id` on every row); no new cross-user read surface.

### 4.3 UI-heavy — UX flows per screen

The page reuses Night Console tokens and components (DESIGN.md §7). It is a
single-column page (max 480px) with its own header and no bottom tab bar; the
existing mini player and Now Playing sheet sit above it.

**Page: RadioJavan (`/radiojavan`)**

- Regions: sticky header (back-to-Harzad, title "RadioJavan", search input),
  feed chip row (Featured / Trending / Popular), scrollable content, mini player,
  now-playing sheet, song sheet.
- States: loading (six skeleton tiles), empty (state box + Refresh), error
  (state box + Retry, canonical copy), search blank vs no results, saving
  (button spinner + disabled), saved (toast + badge), offline (Retry).
- Focus: search input focusable; tiles/rows Enter/Space; Escape closes the
  top-most sheet then leaves the page.

**Screen: Search results** — grouped sections (Songs grid, Artists rows,
Playlists rows) with a section label per group; query is preserved on back; no
result group is rendered when empty, and an all-empty result shows "No matches
for “q”".

**Screen: Song sheet** — cover, title/artist, duration, source badge
"RadioJavan", primary **Play**, secondary **Save to My music**; Save is disabled
while a save runs and becomes "Saved" when the detail says `saved:true`.

**Screen: Artist page** — hero (photo or letter tile, name, follower count) and
a Songs grid; back returns to search results without losing the query.

**Screen: Playlist page** — hero (cover, title, owner, track count) and the
ordered tracks grid; back returns to search results.

**Solved layout rules:** three-column `repeat(3, minmax(0,1fr))` grid with
`min-width:0` tiles (no horizontal scroll); touch targets ≥44px; text contrast
per DESIGN.md §7; reduced-motion override is global.

## 5. Stack & dependencies

- Backend: existing Python 3.12 / aiohttp / python-telegram-bot / SQLAlchemy.
  New RJ client is a thin aiohttp module — no new dependency.
- Frontend: existing React 18 + TypeScript + Vite (single-file build).
- **Strategic tier:** none. No new packages, no paid services.
- **Routine tier:** none expected; if one appears it must be lockfile-installed
  and reported.
- Configuration: new optional env `RJ_API_BASE`, `RJ_PROXY`; both defaulted, so
  an unchanged production `.env` runs (direct egress on the VPS). The base is a
  `create_app(rj_base=…)` parameter (defaulted from settings) so tests inject a
  per-instance fake without re-importing settings.

## 6. Units

> Contract note: every unit consumes the §4.1 normalized shapes and the §4.2
> validation rules; only the producing unit repeats a signature.

### U1 — Walking skeleton: browse → play (KJ1–KJ2)

Outcome: `/radiojavan` serves the SPA, renders the Trending feed, and plays a
song through the Range proxy. In-page navigation is client state only — the URL
never changes after load, so a reload always lands on `/radiojavan`.
Deps: none.
Files: `web/rj_client.py` (new), `web/rj_api.py` (new), `web/app.py`,
`web/frontend/src/rj/*` (new), `web/frontend/src/api/types.ts`,
`web/frontend/src/app.tsx`, `web/frontend/src/main.tsx`,
`web/frontend/src/styles.css`, `web/frontend/src/use-player.ts`,
`tests/test_30_radiojavan.py` (new), `tests/fixtures/rj/*` (new, captured
2026-12-07). U1 lands the browse + stream slice of the kernel e2e; each later
unit extends the same file.
Interfaces produced:

```
GET  /api/rj/browse?feed=<feed>&page=<n>  -> {feed, page, items:RjItem[]}
GET  /api/rj/stream/<id>?initData=        -> 200/206/416 audio (mp3 `link`)
GET  /api/rj/cover/<id>                   -> cached image/jpeg
RjItem -> Track: {track_key:"rj:<id>", has_stream:true,
                  source:"radiojavan", cover_url:"/api/rj/cover/<id>",
                  duration:"m:ss"}
```

`streamUrl()` routes `source === "radiojavan"` to `/api/rj/stream/<id>` before
the library route, so `startTrack`'s `has_stream` gate is satisfied without a
library row.

Criteria: R1, R3, R14.

### U2 — Search and grouped results (KJ3 partial)

Outcome: search box returns songs, artists, and playlists grouped.
Deps: U1.
Files: `web/rj_api.py`, `web/app.py`, `web/frontend/src/rj/search.tsx`,
`web/frontend/src/api/types.ts`.
Interfaces produced: `GET /api/rj/search?q=` → `RjSearch`.
Criteria: R2, R7, R12.

### U3 — Song sheet and Save (KJ5)

Outcome: opening a song shows a sheet; Save downloads the row's mp3 `link`,
delivers to chat, records the library row, and deletes the staging file.
Deps: U1.
Files: `web/rj_api.py`, `web/rj_save.py` (new), `web/app.py`,
`web/frontend/src/rj/song-sheet.tsx`, `utils/library.py`,
`web/frontend/src/api/types.ts`.
Interfaces produced:

```
GET  /api/rj/song/<id>   -> {item:RjItem, saved:bool, lyric?:string|null}
POST /api/rj/save        -> 202 {job_id}
GET  /api/rj/save/<job>  -> {state:<downloading|sending|done|error>,
                             track_key?:string, error?:string}
utils.library.record_track_delivery(tg_id:int, track_key:str,
    fields:dict, file_ref:tuple|None) -> None  # upsert; source rides fields
async def save_rj_song(bot, tg_id:int, song_id:str, *,
                       api) -> {state, track_key, error, file_ref}
```

The existing `record_song_delivery` stays Spotify-only (it hashes a spotdl
Song); `record_track_delivery` is the explicit-key path for `rj:<id>` rows and
wraps the same `_record_delivery_sync` upsert. The save task deletes the staging
file and clears its job entry in `finally`.

Criteria: R4, R8, R9.

### U4 — Artist page

Outcome: search artist row opens a page with a hero and the artist's songs.
Deps: U2.
Files: `web/rj_api.py`, `web/app.py`, `web/frontend/src/rj/artist.tsx`.
Interfaces produced: `GET /api/rj/artist?name=` → `RjArtist`.
Criteria: R5, R12.

### U5 — Public playlist page

Outcome: search playlist row opens the ordered track list.
Deps: U2.
Files: `web/rj_api.py`, `web/app.py`, `web/frontend/src/rj/playlist.tsx`.
Interfaces produced: `GET /api/rj/playlist/<id>` → `RjPlaylist`.
Criteria: R6, R12.

### U6 — Library integration and RJ re-download (KJ6)

Outcome: saved RJ rows mix into My music, stream, and "Get again" restores them
from RadioJavan (never through the Spotify path).
Deps: U3.
Files: `web/app.py`, `utils/library.py`, `utils/resend.py`,
`bot/handlers/music/library.py`, `web/rj_save.py`,
`web/frontend/src/api/types.ts`, `web/frontend/src/use-player.ts`,
`web/frontend/src/components/cover.tsx`,
`web/frontend/src/components/music-tab.tsx`, `web/frontend/src/copy.ts`.
Interfaces produced:

```
Track JSON: + source:"spotify"|"radiojavan"|string
redeliver(bot, chat_id, track) -> ... | "redownload_rj"  # if source=="radiojavan"
save_rj_song(bot, tg_id, song_id, *, api)                # restores file_id
```

`redeliver` returns `redownload_rj` for RJ rows (no Spotify URL exists); both the
app library handler and the chat library handler dispatch that outcome to
`save_rj_song`, so no surface ever calls spotdl with an RJ row.

Criteria: R9, R10.

### U7 — Entry points and contract tests (KJ1, KJ6)

Outcome: the bot command and the in-app link both open the page; the route,
command list, and copy are pinned.
Deps: U1–U6.
Files: `main.py`, `configurations/settings.py`, `web/app.py`,
`web/frontend/src/app.tsx`, `web/frontend/src/copy.ts`,
`tests/test_30_radiojavan.py`, `tests/test_08_endpoints.py`.
Interfaces produced:

```
GET /radiojavan                    -> SPA (byte-equal to index.html)
bot /radiojavan command            -> Web App inline button
set_my_commands                    -> /radiojavan listed in the bot Menu
in-app "RadioJavan" link           -> opens /radiojavan
```

Telegram allows one chat menu button (already "Open Harzad"), so the bot entry
is the `/radiojavan` command in the Menu list plus the in-app link.

Criteria: R11, R16.

### U8 — UX and accessibility polish

Outcome: skeletons, empty/error states, focus order, contrast, reduced motion,
and 375px layout pass the pre-delivery checklist.
Deps: U7.
Files: `web/frontend/src/rj/*`, `web/frontend/src/styles.css`, `DESIGN.md`.
Criteria: R12, R13, R15.

## 7. Verification contract

**Verify command** (run at the end of every unit; recorded in CONVENTIONS.md):

```
uv run pytest -q
cd web/frontend && npm ci && npm run typecheck && npm test && npm run build
```

The built `web/static/index.html` is committed as the snapshot; `test_08`'s
byte-equality extends to the `/radiojavan` route.

**Kernel e2e test:** `tests/test_30_radiojavan.py` drives the real aiohttp app
with a fake RJ upstream: browse → Range stream → save → library row → library
stream. It runs on every unit after U1 and is part of verify.

**Module reviews (immediate, per diff):** U1 (external integration), U3 (save
pipeline + auth boundary), and U6 (source-dispatched re-download) get an
independent review before the next unit starts; the batch review before release
covers U2/U4/U5/U7/U8.

**Accessibility check in verify:** U8's vitest asserts every interactive RJ
element has an accessible name and that the reduced-motion override covers the
new entrances; the §8 keyboard pass is the manual half.

**Definition of done for a unit:** verify green, the unit's criteria
demonstrated by a test or the running app, one commit whose subject ends with
`[001-radiojavan/U<n>]`.

## 8. Walkthrough script (final gate on the release build)

1. Run `/radiojavan` in Telegram; tap the Web App button → the RadioJavan page
   opens with the Night Console theme and no bottom tab bar.
2. Trending renders covers; tap the first song → it plays; open Now Playing and
   seek to the middle; audio continues.
3. Switch Featured and Popular; page a feed; no horizontal scroll at 375px.
4. Search "Sasy": Songs, Artists, and Playlists sections appear; open the artist
   → hero + songs; back restores the query.
5. Open a playlist → ordered tracks; play the third track.
6. Tap Save on a song → button shows progress → toast "Saved to your music" →
   the chat receives one audio message.
7. Open My music → Latest: the saved row shows a RadioJavan badge and a cover;
   play it from there.
8. Edge: search a nonsense string → "No matches" state; kill the upstream fake
   → Retry state with canonical copy; send `Range: bytes=99999999-` → 416.
9. Restart the bot; reopen both pages; the saved track still plays.
10. Reduced-motion on: entrances collapse; keyboard-only: tab to a tile, Enter
    plays, Escape closes the sheet.

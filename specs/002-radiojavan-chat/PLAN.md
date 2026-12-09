# 002-radiojavan-chat — RadioJavan in chat + instant play in the app

## 1. Goal & kernel journey

**Core promise:** The RadioJavan catalog works where the user already is — a
full keyboard browser in chat, and one-tap playback in every app list with an
add-to-My-music key on the player.

**Kernel features:** chat browse, chat search/artist/playlist, chat Play +
Save, web instant play + add-to-My-music.

**Kernel journey** (every step is exercised by the final walkthrough):

- **KJ1** — `/radiojavan` sends a card: Featured, Trending, Popular, Search,
  Open in app.
- **KJ2** — Trending edits that card into the feed list; `▶ 1` delivers the
  first song as chat audio; My music gains no row.
- **KJ3** — `⋯ 1` opens the song card; Save delivers the audio and the row,
  which appears in My music with the RadioJavan badge; the card reads Saved.
- **KJ4** — Search → "Sasy" → artist card → `▶ 1` plays; playlist card →
  `▶ 3` plays.
- **KJ5** — In the Mini App, tapping any tile anywhere plays at once (no
  sheet); the player bar's Add to My music saves the playing track.
- **KJ6** — Reopen the app: saved rows stream from My music; chat still
  browses and plays.

## 2. Scope

**In**

- Chat surface: root menu, the three feeds with paging, typed search, artist
  and public-playlist cards, and a song card (Play / Save / Artist / Open in
  app / Back).
- Chat Play: the mp3 arrives as a normal Telegram audio message with the
  source list's keyboard attached; no library row.
- Chat Save: the existing `save_rj_song`, driven from the card, which reads
  `Saved` once the row is readable.
- Web: instant playback from all four catalog lists, using the visible list as
  the queue, with a separate control for the sheet.
- Web: a player-bar add-to-My-music control for the playing catalog track,
  reusing the existing save job.

**Out (named)**

- Per-song deep links into the Mini App (Open in app goes to `/radiojavan`).
- Chat queue/autoplay across songs, chat playlist saving, chat "My RJ" list.
- Lyrics in chat, RJ video/podcast surfaces, RJ account features.
- New colors, new shadows, new motion vocabulary.

**Backlog options with cost**

- Per-song deep link (`/radiojavan?song=<id>` + app-side routing) — small
  route + one `useEffect`.
- Save-whole-playlist in chat — batch job + rate-limit design.

## 3. Requirements

| ID | Requirement | Acceptance example |
|---|---|---|
| R1 | `/radiojavan` sends a menu card with the three feed buttons, Search, and Open-in-app (the last only when `MINIAPP_URL` is set) | Command handler test: exactly one `send_message`, text contains "RadioJavan", keyboard has `rj:feed:featured:1`/`trending`/`popular`, `rj:search`; with `MINIAPP_URL=""` the web_app button is absent and the card still renders. |
| R2 | A feed card lists radiojavan songs five per page with `[▶ n] [⋯ n]` per row, Previous/Next inside the fetched page, and a **More** key that fetches the next upstream page while one exists | Tapping Trending edits the message in place; the card body lists 5 titles numbered 1–5; `rj:page:<token>:2` shows rows 6–10; from the last local page `rj:more:<token>` fetches upstream page 2 and shows its rows 1–5; an empty upstream page edits to the "No more songs" card, not a crash. |
| R3 | Chat Play delivers the song as an audio message to the caller and creates no library row | Fake bot records one `send_audio` with title/performer; after `join_pending_db_work`, no `rj:<id>` row exists for that user; the staging file is gone. |
| R4 | Chat song card offers Play, Save, Artist (when the row names one), Open in app (when configured), Back; Save records the library row and flips the card to Saved | Detail card edit shows `[▶ Play] [＋ Save]`; after Save, `send_audio` count is 1, a `rj:<id>` row exists for that owner only, and the edited card contains "Saved"; Back restores the originating list card token. |
| R5 | Search is a typed conversation state: menu Search prompts, the next text message (1..100 chars) renders grouped results, `/cancel` and ✖ leave the state, a pasted media link hands off to the download router | `rj:search` sends the prompt and stores `RJ_SEARCH_STATE`; text "Sasy" edits into a card with Songs/Artists/Playlists sections; `/cancel` returns to the menu and the next text is Home again; a Spotify URL during the prompt goes to `dispatch.handle_link` and leaves the state. |
| R6 | Artist and playlist cards render a hero line plus their songs, five per page, with the same Play/Details rows and Back | Artist card text carries the name and follower line, 5 numbered songs; playlist card carries title, owner, track count and the ordered list (first item matches the API order); both `▶` keys deliver audio. |
| R7 | Chat callbacks are private-chat only and token-owner-checked; stale or foreign taps toast and run nothing; payloads stay ≤64 bytes; no media URL or library data reaches chat text | Group tap → one toast, zero sends; user A's token tapped by B → toast; expired token → toast; `utils/keyboards` size assertion covers the patterns; card text contains no media URL. |
| R8 | In the web app, tapping any RJ song tile in any list starts playback immediately with that list as the queue; it never opens the sheet | Vitest: `RjTile` fires `onPlay` (not `onMore`) on click/Enter/Space; page test drives `playFromTracks` with the visible list and index; no `openSong` call on tile activation. |
| R9 | Every RJ tile exposes a separate, labelled control that opens the song sheet | Tile markup has two interactive elements with distinct accessible names ("Play <title>…" and "More about <title>"); keyboard activation of each hits its own handler. |
| R10 | While a RadioJavan catalog track plays, the player bar shows an add-to-My-music control; tapping it runs the existing save job and the UI reflects saving → saved | With `track_key` `rj:160886` and `origin` `catalog`, the bar renders `aria-label="Add to My music"`; the hook posts `/api/rj/save`, polls to done, sets `aria-pressed="true"` and shows the saved toast; a library row with `source="radiojavan"` exists after done; a 401 shows the open-in-Telegram copy. |
| R11 | Chat cards reuse the library card machinery: 8-hex tokens in the `rj_pages` store (300 s TTL), in-place edit with a fresh-message fallback, plain text, owner id stored in the snapshot | Two cards of the same feed coexist (two tokens); deleting the clicked message resends a fresh card with the same content; a stale token after TTL answers the toast. |
| R12 | Chat delivery is a registered background task, so a tap never blocks other updates and /tasks can see it | Play creates one task of kind `radiojavan`, finishes it `done` with note "sent"; two rapid Play taps on the same song produce one task/send and a "busy" toast for the second. |
| R13 | Web additions keep the house a11y and token rules | New `.rj-*` rules contain no literal hex/rgb; new controls have accessible names, keyboard operation, visible focus, `aria-pressed` for saved, and the global reduced-motion rule still applies. |

## 4. Active risk modules

### 4.1 External system — RadioJavan API and media CDN

Wire contract, validation, and failure mapping are unchanged from
`specs/001-radiojavan/PLAN.md §4.1`; no endpoint is added. Chat reuses
`application.bot_data["rj_client"]` (already configured with
`RJ_API_BASE`/`RJ_PROXY`) and the verified fake in
`tests/test_30_radiojavan.py`. `RjNotFound`/`RjUnavailable`/`RjTimeout` become
one honest card or toast, never an upstream body. Each delivery resolves the
media URL once through `media_url` (shared signed-link cache); chat cards are
text-only, so no cover fetch is added.

### 4.2 Auth / user data — chat trust boundary

Trust boundaries: the Telegram update (user id, chat id, callback data), the
token store, and the library row.

- Every RJ callback checks `chat.type == "private"` first (one toast
  otherwise) and resolves an 8-hex token from `rj_pages` whose `tg_id` equals
  `effective_user.id`.
- Play and Save deliver to `effective_user.id`, never to a chat id from the
  callback.
- Save keeps the 001 rules: id validated before upstream, media URL only on
  `RJ_MEDIA_HOSTS`, staging removed in `finally`, 50 MB ceiling, row unique
  per `(tg_id, track_key)`.
- No media URL, path, or row is echoed into chat text; errors use fixed copy.
- Play creates a task owned by `owner_user_id`/`chat_id`; the per-user busy
  flag is in-memory and expires with the task.

### 4.3 UI-heavy — flows per screen

All new surfaces reuse the Night Console tokens (`DESIGN.md`). Chat cards are
plain text (owner decision) with the existing `[▶ n] [⋯ n]` rhythm.

| Screen | Entry | Body | Controls | States |
|---|---|---|---|---|
| Menu | `/radiojavan` | title + one-line promise | 3 feeds / Search / Open in app | Mini App unset → no web button |
| Feed | `rj:feed:<feed>:1` | "Trending · page 1" + 5 numbered songs | ▶/⋯ per row, ◀/Next, More, Search, Menu | loading = card is edited to "Loading…"; empty upstream = "No more songs"; upstream failure = error card with Retry |
| Song card | `rj:d:<token>:<i>` | title, artist, album if any, duration, source badge | Play, Save, Artist, Open in app, Back | saving = Save disabled "Saving…"; done = "Saved"; error = inline error line; stale = toast |
| Search prompt | `rj:search` | "Send a song, artist, or playlist name." | ✖ Cancel | query >100 → "That search is too long."; empty text ignored; media link → download router |
| Search results | text during `RJ_SEARCH_STATE` | header + Songs/Artists/Playlists sections | ▶/⋯, artist rows, playlist rows, New search | no match = "No matches for “q”" card with New search |
| Artist / playlist | `rj:art:<token>` / `rj:pl:<token>` | hero line + 5 numbered songs per page | ▶/⋯, ◀/Next, Back | empty list = "No songs here"; failure = error card with Retry |

Web: instant play is the tile's primary action; the sheet affordance is a
second, visually quiet key (⋯) in the tile's corner and on the player bar for
the playing track. No layout region moves.

## 5. Stack & dependencies

Unchanged from `specs/001-radiojavan/PLAN.md §5`: aiohttp, python-telegram-bot,
React/Vite. No new dependency or service; tokens, task registry, keyboards and
the save pipeline already exist.

## 6. Units

### U1 — Chat skeleton: menu, feeds, Play

**Outcome:** `/radiojavan` opens a keyboard menu; any feed renders a paged song
card; `▶ n` delivers that song as chat audio; no library row.

**Deps:** none. **Files:** `bot/handlers/radiojavan.py`,
`utils/constants/keyboards.py`, `utils/constants/states.py`,
`utils/copy.py`, `utils/keyboards.py`, `utils/tasks.py` (the
`radiojavan` task label), `bot/handlers/callbacks.py`, `web/rj_save.py`,
`tests/test_31_rj_chat.py`.

**Interfaces produced:**

```python
# web/rj_save.py
async def deliver_rj_song(bot, tg_id: int, song_id: str, *,
                          api: RjClient, save: bool) -> dict:
    """{state: "done"|"error", track_key: "rj:<id>", error, file_ref}.
    save=False delivers audio only (R3); save=True is save_rj_song (R4)."""

# bot/handlers/radiojavan.py
RJ_STORE = "rj_pages"     # TokenStore name, TTL 300 s
# snapshot shapes
#   feed:   {"kind": "feed", "feed": str, "upstream_page": int,
#            "items": [item, ...20], "tg_id": int}
#   detail: {"kind": "detail", "item": dict, "tg_id": int,
#            "back": str | None}   # back = a list token
```

Callback patterns (produced in `utils/constants/keyboards.py`, consumed by
`callbacks._SHARED_SPECS`):

```
rj:menu                          RJ_MENU
rj:feed:<featured|trending|popular>:<page>    RJ_FEED_PATTERN
rj:page:<token>:<n>              RJ_PAGE_PATTERN
rj:more:<token>                  RJ_MORE_PATTERN
rj:row:<token>:<i>               RJ_ROW_PATTERN      # play
rj:d:<token>:<i>                 RJ_DETAIL_ROW_PATTERN   # open detail
```

**Criteria:** R1, R2, R3, R7 (feed/menu part), R11, R12 (Play).

### U2 — Song card: Save, Artist, Open in app, Back

**Outcome:** `⋯ n` opens the song card; Save delivers + records, card reads
Saved; Artist opens the artist card (rows from U4); Open in app opens
`/radiojavan`; Back returns to the list.

**Deps:** U1. **Files:** `bot/handlers/radiojavan.py`, `utils/keyboards.py`,
`utils/copy.py`, `bot/handlers/callbacks.py`, `tests/test_31_rj_chat.py`.

**Interfaces produced:** detail-action pattern
`rj:(play|save|back):<token>` (`RJ_DETAIL_PATTERN`) plus the artist/playlist
open pattern `rj:art:<token>` / `rj:pl:<token>` (consumed by U4).

**Criteria:** R4, R7 (detail part), R11.

### U3 — Chat search

**Outcome:** Search prompts, the next message renders grouped
songs/artists/playlists, New search repeats it, /cancel or ✖ exits.

**Deps:** U2. **Files:** `bot/handlers/radiojavan.py`,
`utils/constants/states.py`, `utils/copy.py`, `utils/keyboards.py`,
`bot/conversations/main.py`, `bot/handlers/callbacks.py`,
`tests/test_31_rj_chat.py`.

**Interfaces produced:**

```python
RJ_SEARCH_STATE = 7            # utils/constants/states.py
rj:search                      # RJ_SEARCH_START (prompt)
rj:results:<token>:<n>         # RJ_RESULTS_PAGE_PATTERN (songs page)
# search snapshot: {"kind": "search", "query": str,
#                   "songs": [...], "artists": [...], "playlists": [...],
#                   "tg_id": int}
```

**Criteria:** R5, R6 (search rows feed U4 cards), R7, R11.

### U4 — Artist and playlist cards

**Outcome:** Artist/playlist cards render their songs with play/details,
paging, and Back to the results that produced them.

**Deps:** U2, U3. **Files:** `bot/handlers/radiojavan.py`,
`utils/keyboards.py`, `utils/copy.py`, `tests/test_31_rj_chat.py`.

**Interfaces produced:** artist/playlist snapshots
`{"kind": "artist"|"playlist", "title": str, "sub": str,
  "items": [item, ...], "tg_id": int, "back": str | None}`.

**Criteria:** R6, R7, R11.

### U5 — Web instant play and the details key

**Outcome:** In all four RJ lists, activating a song starts playback with that
list as the queue; a separate labelled key opens the sheet.

**Deps:** none. **Files:** `web/frontend/src/rj/tile.tsx`,
`web/frontend/src/rj/radiojavan-page.tsx`, `web/frontend/src/rj/artist.tsx`,
`web/frontend/src/rj/playlist.tsx`, `web/frontend/src/rj/search.tsx`,
`web/frontend/src/styles.css`, `web/frontend/src/copy.ts`,
`web/frontend/src/__tests__/rj.test.ts`.

**Interfaces produced:**

```ts
// tile.tsx
export function RjTile(props: {
  track: Track; index: number;
  onPlay: () => void;      // starts playback now (R8)
  onMore: () => void;      // opens the sheet (R9)
}): JSX.Element;
export function tileMoreLabel(track: Track): string;
```

**Criteria:** R8, R9, R13 (styles/keyboard names).

### U6 — Web player-bar add-to-My-music

**Outcome:** While a catalog RJ track plays, the player bar's add control runs
the existing save job and reflects saved state.

**Deps:** U5. **Files:** `web/frontend/src/use-player.ts` (expose nothing new
beyond the track), `web/frontend/src/components/player-bar.tsx`,
`web/frontend/src/rj/use-rj-save.ts` (new hook),
`web/frontend/src/rj/song-sheet.tsx` (reuse the hook),
`web/frontend/src/app.tsx` (toast), `web/frontend/src/copy.ts`,
`web/frontend/src/__tests__/rj.test.ts`.

**Interfaces produced:**

```ts
export function rjSongId(track: Track | null): string | null; // "rj:<id>" | null
export function canSaveRj(track: Track | null): boolean;      // origin==="catalog" && source==="radiojavan"
export function useRjSave(songId: string | null): {
  state: "idle" | "saving" | "saved" | "error";
  error: string;
  save: () => void;
};
```

**Criteria:** R10, R13.

### U7 — Polish, copy, docs, verification

**Outcome:** Chat states and web a11y are pinned by tests; design notes match
the new surfaces; verify is green and the walkthrough runs.

**Deps:** U1–U6. **Files:** `tests/test_31_rj_chat.py`,
`tests/test_30_radiojavan.py`, `web/frontend/src/__tests__/rj.test.ts`,
`DESIGN.md`, `CONVENTIONS.md`, `web/static/index.html`.

**Criteria:** R12 (busy path), R13, and the copy-pin test extended to the new
keys.

## 7. Verification contract

```
uv run pytest -q
cd web/frontend && npm ci && npm run typecheck && npm test && npm run build
```

- **Kernel e2e test:** `tests/test_31_rj_chat.py` drives the real handlers with
  the fake RJ upstream from `tests/test_30_radiojavan.py` and a fake bot:
  menu → feed → Play → (no library row) → details → Save → (row) → search →
  artist → playlist. It runs after U1 and on every later unit.
- **Web test:** `web/frontend/src/__tests__/rj.test.ts` pins the tile
  contracts (`tileLabel`, `tileMoreLabel`), `rjSongId`/`canSaveRj`, and the
  streamUrl origin routing.
- **A11y check in verify:** the token-only `.rj-*` scan (R13), accessible-name
  tests for both tile controls, and the reduced-motion rule.
- **Definition of done:** verify green, the unit's behavior demonstrated by the
  e2e test or the running app, one commit whose subject ends with
  `[002-radiojavan-chat/U<n>]`.

## 8. Walkthrough script

1. `/radiojavan` → menu card: three feeds, Search, Open in app.
2. Trending → 5 songs; ▶ 1 → audio arrives in chat; My music gains no row.
3. ⋯ 1 → song card → Save → audio + a My music row with the RadioJavan badge;
   the card reads Saved.
4. Back → the feed card returns; Next/More page forward; Prev pages back.
5. Search → "Sasy" → songs/artists/playlists; artist → play a song; back;
   playlist → play track 3; back.
6. Tap a card from a group: toast "private chat only", nothing sends.
7. Wait 5 minutes, tap ▶ on the old card: stale toast, nothing sends.
8. Mini App `/radiojavan`: tap a Trending tile → plays at once, no sheet;
   player bar Add to My music → toast + audio + My music row; key reads saved.
9. ⋯ on a tile → sheet with details, Save, lyrics; Play there still plays.
10. Restart the bot; reopen the app: saved rows play, chat browsing works.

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

- Chat: root menu, three feeds with paging, typed search, artist and public
  playlist cards, and a song card with Play / Save / Artist / Open in app /
  Back.
- Chat Play: the mp3 as a Telegram audio message with the list's keyboard; no
  library row. Chat Save: the existing `save_rj_song`, card reads `Saved`.
- Web: instant playback from all four catalog lists (visible list = queue),
  a separate sheet control, and a player-bar add-to-My-music key.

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
| R1 | `/radiojavan` in a private chat sends a menu card (three feeds, Search, Open in app only with `MINIAPP_URL`); in a group, one line and no keyboard | Private: one `send_message` with `rj:feed:featured:1`/`trending`/`popular` and `rj:search`; `MINIAPP_URL=""` drops only the web_app button. Group: `reply_markup is None`. |
| R2 | A feed card pages five songs at a time inside the fetched upstream page, and a **More** key on the last local page fetches the next upstream page | Trending edits in place, 5 titles; `rj:page:<token>:2` shows rows 6–10 and `▶ 1` delivers row 6; `rj:more:<token>` fetches upstream page 2; an empty page edits to "No more songs" + Back/Menu. |
| R3 | Chat Play delivers the song as an audio message carrying the list's keyboard and creates no library row | Fake bot records one `send_audio` with title/performer and a non-null `reply_markup`; after awaiting the task, no `rj:<id>` row exists for that user; the staging file is gone. |
| R4 | Song card: Play, Save, Artist (when named), Open in app (when configured), Back; Save records the row and flips to Saved; Back returns to the list **on its page** | After Save: one `send_audio`, one `rj:<id>` row for that owner, card contains "Saved"; opening a row on feed page 2 then Back re-renders page 2. |
| R5 | Search is a typed conversation state: prompt, next text (1..100) renders grouped results, `/cancel`/✖ exits, a media link hands off | `rj:search` stores `RJ_SEARCH_STATE` + card ref; "Sasy" edits into Songs/Artists/Playlists; `/cancel` returns to the menu; a Spotify URL goes to `dispatch.handle_link` and leaves the state. |
| R6 | Artist/playlist cards: hero line + songs, five per page, same rows, Back | Artist card carries name + follower line, 5 songs; playlist card title/owner/count and ordered items; both `▶` deliver; Back returns to the results. |
| R7 | Chat callbacks: private-only, token-owner-checked, stale/foreign taps toast and run nothing, payloads ≤64 bytes, feed page validated 1..`RJ_MAX_PAGE`, catalog strings escaped, no media URL in text | Group tap → a toast and zero sends; another user's token → toast; expired token → toast; `rj:feed:trending:0`/`99999` → "Bad page." without an upstream call; `A <b> & B` renders literally. |
| R8 | In Telegram, tapping any RJ tile plays immediately with that list as the queue, never the sheet; without initData it opens the sheet | jsdom: Play fires `onPlay` (not `onMore`) on click/Enter/Space; page test drives `playFromTracks(list, index)`; empty `activeInitData()` makes the same tap call `onMore`. |
| R9 | Every RJ tile exposes a separate labelled control that opens the sheet, and the two controls never fire each other | Two real buttons with distinct accessible names ("Play <title>…", "More about <title>"); clicking More does not call `onPlay` (and vice versa); no interactive wrapper with `role="button"`. |
| R10 | While a catalog RJ track plays, the player bar's add key probes saved state, runs the save job, and reflects saving → saved | `rj:160886`/`origin:"catalog"`: `aria-label="Add to My music"`, probe of `/api/rj/song/160886` seeds saved; Save polls to done, sets `aria-pressed="true"` + toast; 409 → "Already saving…", 401 → open-in-Telegram copy; changing track resets. |
| R11 | Chat cards reuse the library machinery: 8-hex tokens in `rj_pages` (300 s TTL) carrying `tg_id`, `page`, `page_size`; in-place edit with fresh-message fallback; plain text; ≤8 keyboard rows | Two feed cards coexist; deleting the clicked message resends a fresh card; a stale token toasts; every keyboard has ≤8 rows. |
| R12 | Play and Save run as registered background tasks with an awaitable worker, so taps never block updates and /tasks sees them | One `radiojavan` task per tap, tests await `task.worker`, finish `done`/note "sent"; a second tap while one runs → "busy" toast, no second task. Busy key is per user. |
| R13 | Web additions keep house a11y and token rules | New controls are `.rj-`-prefixed with no literal hex/rgb (the R15 scan covers them), have accessible names, keyboard operation, focus, `aria-pressed`, and reduced-motion still applies. |

## 4. Active risk modules

### 4.1 External system — RadioJavan API and media CDN

Wire contract, validation, and failure mapping are unchanged from
`specs/001-radiojavan/PLAN.md §4.1`; no endpoint is added. Chat reuses
`application.bot_data["rj_client"]` (already configured with
`RJ_API_BASE`/`RJ_PROXY`) and the verified fake in
`tests/test_30_radiojavan.py`. `RjNotFound`/`RjUnavailable`/`RjTimeout` become
one honest card or toast, never an upstream body. Each delivery resolves the
media URL once through `media_url` (shared signed-link cache); chat cards are
text-only, so no cover fetch is added. Chat paging reads the same
20-item upstream pages as the web (`page` 1..500).

### 4.2 Auth / user data — chat trust boundary

Trust boundaries: the Telegram update (user id, chat id, callback data), the
token store, the task registry, and the library row.

- RJ callbacks check `chat.type == "private"` first (one toast otherwise) and
  resolve an 8-hex token from `rj_pages` whose `tg_id` equals
  `effective_user.id`.
- Play/Save deliver to `effective_user.id`, never a chat id from the callback.
- Save keeps the 001 rules (id before upstream, `RJ_MEDIA_HOSTS`, staging
  removed in `finally`, 50 MB cap, unique `(tg_id, track_key)`).
- Catalog strings pass through `escape_html`; no media URL, path, or row
  reaches chat text.
- Play and Save create tasks owned by `owner_user_id`/`chat_id`; one per-user
  `rj_busy` entry covers both and clears in the task's `finally`.

### 4.3 UI-heavy — flows per screen

All surfaces reuse the Night Console tokens (`DESIGN.md`). Chat cards are
plain text with the library's `[▶ n] [⋯ n]` rhythm. **Row budget: ≤8
keyboard rows per card.**

| Screen | Entry | Body | Keyboard (rows) | States |
|---|---|---|---|---|
| Menu | `/radiojavan` | title + one-line promise | feeds (2) / Search+Open (1) | group chat → one-line reply, no keyboard |
| Feed | `rj:feed:<feed>:1` | "Trending · page 1" + 5 numbered songs | 5 × (▶ n, ⋯ n) + pager (Prev, Next or More) + Search/Menu | loading = "Loading…"; empty = "No more songs" + Back/Menu; failure = error + Retry/Back |
| Song card | `rj:d:<token>:<i>` | title, artist, album, duration, source badge | Play/Save + Artist/Open (when present) + Back | saving = disabled "Saving…"; done = "Saved"; error = inline line; stale = toast |
| Search prompt | `rj:search` | "Send a song, artist, or playlist name." | ✖ Cancel | >100 chars → "That search is too long."; empty text ignored; media link → download router |
| Search results | text in `RJ_SEARCH_STATE` | header + Songs/Artists/Playlists | 3 × (▶ n, ⋯ n) + 2 artists + 2 playlists + pager + New search/Menu | no match = "No matches for “q”" + New search |
| Artist / playlist | `rj:ar:<token>` / `rj:pl:<token>` | hero line + 5 numbered songs | 5 × (▶ n, ⋯ n) + pager + Back/Menu | empty = "No songs here" + Back |

Search snapshots keep full 10/10/10 groups and page them 3/2/2; Next stays
enabled while any group has more.

Web: instant play is the tile's primary action; the sheet has a second quiet
key. Without initData, Play opens the sheet (`/api/rj/stream` is
authenticated). The player-bar add key exists only for catalog RJ tracks.

## 5. Stack & dependencies

Unchanged from `specs/001-radiojavan/PLAN.md §5`: aiohttp, python-telegram-bot,
React/Vite. No new runtime dependency or service; tokens, task registry,
keyboards and the save pipeline already exist. Two **dev-only** test
dependencies are added: `jsdom` and `@testing-library/react` (R8–R10 need a
DOM; the app bundle is untouched), with `vitest.config.ts` switched to
`environment: "jsdom"` and `include: ["src/**/*.test.{ts,tsx}"]`.

## 6. Units

### U1 — Chat skeleton: menu, feeds, Play

**Outcome:** `/radiojavan` opens a keyboard menu; feeds render paged song
cards; `▶ n` delivers audio with the list keyboard; no library row.

**Deps:** none. **Files:** `bot/handlers/radiojavan.py`,
`utils/constants/keyboards.py`, `utils/constants/states.py`,
`utils/copy.py`, `utils/keyboards.py`, `utils/tasks.py`,
`bot/handlers/callbacks.py`, `web/rj_save.py`,
`tests/test_31_rj_chat.py`, `tests/test_30_radiojavan.py`.

**Interfaces produced:**

```python
# web/rj_save.py
async def deliver_rj_song(bot, tg_id: int, song_id: str, *, api: RjClient,
                          save: bool, reply_markup=None) -> dict:
    """{state: "done"|"error", track_key: "rj:<id>", error, file_ref}.
    save=False: audio only (R3). save=True: audio + row (R4).
    reply_markup is attached to the send_audio in both modes."""

# utils/tasks.py — the registry gains an awaitable worker handle
Task.worker: asyncio.Task | None
def attach(self, token: str, worker: asyncio.Task) -> None: ...
TASK_LABELS["radiojavan"] = "Delivering"

# bot/handlers/radiojavan.py
RJ_STORE = "rj_pages"     # TokenStore name, TTL 300 s
# snapshots (list snapshots always carry page, page_size, tg_id)
#   feed:   {"kind": "feed", "feed": str, "upstream_page": int,
#            "items": [item, ...], "page": int, "page_size": 5, "tg_id": int}
#   detail: {"kind": "detail", "item": dict, "tg_id": int,
#            "back": {"token": str, "page": int} | None}
```

Row index semantics: `i` is the position **within the rendered page** (1..5);
the handler resolves `items[(page - 1) * page_size + i - 1]`.

Callback patterns (`utils/constants/keyboards.py`, consumed by
`callbacks._SHARED_SPECS`):

```
rj:menu
rj:feed:<featured|trending|popular>:<page>   # page validated 1..RJ_MAX_PAGE
rj:page:<token>:<n>
rj:more:<token>
rj:row:<token>:<i>        # play, rendered-page index
rj:d:<token>:<i>          # open detail
```

**Criteria:** R1, R2, R3, R7 (menu/feed/page/escape), R11, R12 (Play). The
001 command test (`test_radiojavan_command_is_honest_without_a_mini_app`) is
rewritten here for the menu contract and `RJ_COMMAND_OFFLINE` is retired.

### U2 — Song card: Save, Artist, Open in app, Back

**Outcome:** `⋯ n` opens the song card; Save records and reads Saved; Artist
opens an artist card (rows from U4); Open in app opens `/radiojavan`; Back
returns to the list page.

**Deps:** U1. **Files:** `bot/handlers/radiojavan.py`, `utils/keyboards.py`,
`utils/copy.py`, `bot/handlers/callbacks.py`, `tests/test_31_rj_chat.py`.

**Interfaces produced:** detail actions `rj:(play|save|back):<token>`
(`RJ_DETAIL_PATTERN`), and minted entity tokens
`rj:ar:<token>` (snapshot `{"kind":"artist","name":str,"title":str,
"tg_id":int,"back":{...}|None}`) and `rj:pl:<token>`
(`{"kind":"playlist","playlist_id":str,"title":str,...}`). The search results
render mints up to 2 artist + 2 playlist tokens; the detail Artist key mints
one from `item["artist"]`. There is no index form — a token names exactly one
entity.

**Criteria:** R4, R7 (detail/back), R11.

### U3 — Chat search

**Outcome:** Search prompts; the next message renders grouped results; New
search repeats; /cancel or ✖ exits.

**Deps:** U2. **Files:** `bot/handlers/radiojavan.py`,
`utils/constants/states.py`, `utils/copy.py`, `utils/keyboards.py`,
`bot/conversations/main.py`, `bot/handlers/callbacks.py`,
`tests/test_31_rj_chat.py`.

**Interfaces produced:**

```python
RJ_SEARCH_STATE = 7                       # utils/constants/states.py
RJ_SEARCH_CARD_KEY = "rj_search_card"     # user_data: (chat_id, message_id)
rj:search / rj:newsearch                  # prompt entry
rj:results:<token>:<n>                    # results page
# search snapshot: {"kind": "search", "query": str, "songs": [...],
#                   "artists": [...], "playlists": [...], "page": int,
#                   "page_size": {"songs": 3, "artists": 2, "playlists": 2},
#                   "tg_id": int}
```

The conversation block mirrors `LIBRARY_SEARCH_STATE`: custom `/cancel`
before the task-cancel command, custom media-link handler returning
`HOME_STATE`, and the card reference popped on cancel/link.

**Criteria:** R5, R6 (rows feed U4), R7, R11.

### U4 — Artist and playlist cards

**Outcome:** Artist/playlist cards render their songs with play/details,
paging, and Back to the results that produced them.

**Deps:** U2, U3. **Files:** `bot/handlers/radiojavan.py`,
`utils/keyboards.py`, `utils/copy.py`, `tests/test_31_rj_chat.py`.

**Interfaces produced:** artist/playlist snapshots add `items`, `page`,
`page_size`, `sub`, and `back` to the U2 shapes; the card page pattern is
`rj:page:<token>:<n>` (shared with feeds).

**Criteria:** R6, R7, R11.

### U5 — Web instant play and the details key

**Outcome:** All four lists play on activation with the list as queue; a
separate labelled key opens the sheet; the two never cross-fire.

**Deps:** none. **Files:** `web/frontend/src/rj/tile.tsx`,
`web/frontend/src/rj/radiojavan-page.tsx`, `web/frontend/src/rj/artist.tsx`,
`web/frontend/src/rj/playlist.tsx`, `web/frontend/src/rj/search.tsx`,
`web/frontend/src/styles.css`, `web/frontend/src/copy.ts`,
`web/frontend/src/__tests__/rj.test.tsx`, `vitest.config.ts`,
`package.json`, `package-lock.json`, `tests/test_30_radiojavan.py`.

**Interfaces produced:**

```tsx
// tile.tsx — a non-interactive wrapper; two sibling real buttons
export function RjTile(props: {
  track: Track; index: number;
  onPlay: () => void;      // starts playback now (R8), or the sheet when anonymous
  onMore: () => void;      // opens the sheet (R9)
}): JSX.Element;
export function tileMoreLabel(track: Track): string;

// ArtistView / PlaylistView / SearchResults gain `onMore(tracks, index)`
// alongside the existing `onOpenSong(tracks, index)`.
```

Markup: `<div className="tile">` wrapper (no role/tabIndex) + `<button
className="rj-tile-play" aria-label={tileLabel(track)}>` + sibling `<button
className="rj-tile-more" aria-label={tileMoreLabel(track)}>`. Both are native
buttons; the Play handler checks `activeInitData()` and calls `onMore` when
empty. `tests/test_30_radiojavan.py`'s 001 a11y assertions are updated to this
markup in this unit.

**Criteria:** R8, R9, R13.

### U6 — Web player-bar add-to-My-music

**Outcome:** The player bar's add key probes saved state, runs the existing
save job, and reflects saving → saved.

**Deps:** U5. **Files:** `web/frontend/src/components/player-bar.tsx`,
`web/frontend/src/rj/use-rj-save.ts` (new hook),
`web/frontend/src/rj/song-sheet.tsx`,
`web/frontend/src/rj/radiojavan-page.tsx`, `web/frontend/src/app.tsx`,
`web/frontend/src/copy.ts`, `web/frontend/src/__tests__/rj.test.tsx`.

**Interfaces produced:**

```ts
export function rjSongId(track: Track | null): string | null;
export function canSaveRj(track: Track | null): boolean; // origin catalog + source radiojavan
export function useRjSave(songId: string | null, opts?: { initialSaved?: boolean }): {
  state: "idle" | "saving" | "saved" | "error";
  error: string;
  save: () => void;
};
```

The hook probes `/api/rj/song/<id>` on every `songId` change while
authenticated (seeded by `initialSaved` for the sheet), resets on change,
ignores polls from a stale id/unmount, maps 409 to `saving` + "Already saving
— check My music in a moment.", 401 to `rjSaveNeedsTelegram`. `PlayerBar` gains `onToast`; both
hosts (`app.tsx` and `radiojavan-page.tsx`) pass it.

**Criteria:** R10, R13.

### U7 — Polish, copy, docs, verification

**Outcome:** Chat states and web a11y are pinned by tests; design notes match
the new surfaces; verify is green and the walkthrough runs.

**Deps:** U1–U6. **Files:** `tests/test_31_rj_chat.py`,
`tests/test_30_radiojavan.py`, `web/frontend/src/__tests__/rj.test.tsx`,
`DESIGN.md`, `CONVENTIONS.md`, `web/static/index.html`.

**Criteria:** R12 (busy path), R13, copy pins extended to the new keys.

## 7. Verification contract

```
uv run pytest -q
cd web/frontend && npm ci && npm run typecheck && npm test && npm run build
```

- **Kernel e2e test:** `tests/test_31_rj_chat.py` drives the real handlers with
  the fake RJ upstream from `tests/test_30_radiojavan.py` and a fake bot,
  awaiting `task.worker` for every delivery: menu → feed page 1 → Play (no
  row) → page 2 Play → details → Save (row) → Back (page 2) → search →
  artist → playlist.
- **Web test:** `web/frontend/src/__tests__/rj.test.tsx` runs under jsdom +
  Testing Library: tile Play/More exclusivity, `aria-pressed`, the save hook's
  probe/409/401/reset paths, plus the pure `tileLabel`/`tileMoreLabel`/
  `rjSongId`/`canSaveRj`/`streamUrl` contracts.
- **A11y check in verify:** the token-only `.rj-*` scan (R13), accessible names
  for both tile controls, and the reduced-motion rule.
- **Definition of done:** verify green, the unit's behavior demonstrated by the
  e2e test or the running app, one commit whose subject ends with
  `[002-radiojavan-chat/U<n>]`.

## 8. Walkthrough script

1. `/radiojavan` → menu card: three feeds, Search, Open in app.
2. Trending → 5 songs; ▶ 1 → audio arrives in chat with the list keyboard; My
   music gains no row.
3. Next → page 2; ▶ 1 plays row 6; ⋯ 1 → song card → Save → audio + a My
   music row; the card reads Saved; Back → feed page 2.
4. Search → "Sasy" → songs/artists/playlists; artist → play a song; back;
   playlist → play track 3; back.
5. In a group, `/radiojavan` replies with one line and no keyboard; a card
   tapped by a second user stays inert (stale toast, nothing sends).
6. Wait 5 minutes, tap ▶ on the old card: stale toast, nothing sends.
7. Mini App `/radiojavan`: tap a Trending tile → plays at once, no sheet;
   player bar Add to My music → toast + audio + My music row; the key reads
   saved.
8. ⋯ on a tile → sheet with details, Save, lyrics; Play there still plays.
9. Outside Telegram (no initData), tapping a tile opens the sheet, not a
   broken player.
10. Restart the bot; reopen the app: saved rows play, chat browsing works.

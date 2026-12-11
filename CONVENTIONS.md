# Conventions — harzad_bot

One page. A rule a machine can check lives in a test, not here.

## Naming

- Python modules: `snake_case`; RadioJavan code prefixes `rj_` (`web/rj_client.py`,
  `web/rj_api.py`). "RJ" in identifiers means RadioJavan; the page is labeled
  "RadioJavan" in all user-facing copy.
- TypeScript: components `PascalCase` in `web/frontend/src/rj/`; hooks
  `useThing`; API shapes mirror `web/app.py` JSON exactly.
- Library keys for RadioJavan rows: `rj:<song id>`; `source = "radiojavan"`.
  Spotify rows keep their existing keys and `source = "spotify"`.
- Chat RadioJavan surfaces: callbacks under the `rj:` namespace
  (`utils/constants/keyboards.py`), snapshots in the `rj_pages` token store
  (300 s TTL, `tg_id` inside every snapshot), search input in
  `RJ_SEARCH_STATE = 7` (`utils/constants/states.py`). Cards are plain text
  with the library's `[▶ n] [⋯ n]` rhythm.
- Chat delivery is one function:
  `web/rj_save.py:deliver_rj_song(..., save=, reply_markup=None)` — `save=False`
  is Play (audio only), `save=True` is Save (audio + row). Search prompt state:
  `RJ_SEARCH_STATE = 7` with `RJ_SEARCH_CARD_KEY` in `user_data`.
- Twitter GIF code: callbacks under the `gif:` namespace, numeric ids only
  (`<gif_id>`, `<pack_id>`, page numbers) — no in-memory tokens, so buttons
  keep working after a restart. `gif:0` / `pack_id=None` is the implicit
  **Unsorted** bucket. Pack-name prompt: `GIF_PACK_NAME_STATE = 8` with
  `GIF_PACK_CARD_KEY` in `user_data` (`kind: "new" | "rename"`), one state
  for both; the group-1 text fallback finishes a pre-`/start` prompt, and the
  group-1 dispatcher is wrapped to clear a pending card before a pasted link.
  X links resolve through `connectors/twitter.py`; the client is injected as
  `bot_data["tw_client"]` and the audio prober as `bot_data["tw_probe"]`
  (tests inject both; never monkeypatch the client). Downloads register a
  task whose `asyncio` worker is attached with `registry.attach`, so tests
  await `task.worker` and `/tasks` Cancel works.
- Shared-chain/conversation handlers return `None`; a non-`None` return
  becomes the conversation state (a `Task` return becomes `PendingState`,
  which drops every update in that chat until it finishes).

## Errors

- API errors are JSON `{"error": "<user-facing sentence>"}` with the existing
  status contract: 400 bad input, 401 anonymous where auth is required, 404
  unknown id, 409 conflict/active job, 502 upstream failure, 503 DB
  unavailable, 504 upstream timeout.
- Never pass an upstream/provider error body to the client and never log
  credentials or media URLs.
- Client copy mirrors the canonical deck in `web/frontend/src/copy.ts`; new
  user-facing strings are added there and pinned by tests.

## Media and data

- Metadata-only storage stands: a download is staged, sent, and deleted in a
  `finally`. No RadioJavan media bytes are cached or served from disk.
- Twitter GIFs follow the same staging rule: the MP4 is downloaded to a temp
  file, probed, sent with `send_animation`, and deleted; only the Telegram
  `file_id` and metadata persist. A tweet is a GIF when the media has a
  video stream and **no audio stream** — media type alone is not the signal.
- Every per-user row carries `tg_id`; a request only ever reads the verified
  user's data.
- The client never receives a playable provider URL; playback crosses the
  server Range proxy.

## Tests

- Backend: pytest, async, aiohttp `TestClient` against the real `create_app`.
  Third-party HTTP is faked at the wire (a test server injected via the
  `*_API_BASE` env), never monkeypatched inside the client.
- Frontend: vitest for pure logic (mappers, `streamUrl` routing, queue
  operations); since 002 U5 the same runner uses jsdom + Testing Library for
  the tile / player-add-key interaction and a11y contracts. Network is always
  stubbed — no live calls in unit tests.
- Live calls are `@pytest.mark.live` and excluded by default (`-m 'not live'`).
- Copy pins read the React source tree.

## Commits

- One unit per commit, subject `<type>: <outcome> [001-radiojavan/U<n>]`
  (`feat: RJ trending feed [001-radiojavan/U1]`). Types: feat, fix, test, docs,
  refactor, chore.
- Never implement on `main` uninvited; the cycle branch is `radiojavan`.

## Verify (run before every unit commit)

```
uv run pytest -q
cd web/frontend && npm ci && npm run typecheck && npm test && npm run build
```

The SPA build is committed to `web/static/index.html`; it is served byte-identical
at `/` and `/radiojavan`.

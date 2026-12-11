# Inline callback data (UX redesign §16).
#
# Two families:
#  1. NAV callbacks name a destination screen/state and are stateless —
#     they work from any state and before /start. Legacy ids from the
#     pre-redesign menu tree are kept as aliases and mapped in
#     bot/navigation.py, so buttons on old messages keep working.
#  2. ACTION callbacks carry an 8-hex token that identifies the exact
#     original action (a specific URL, a specific result set, a specific
#     task). Tokens are opaque, short-lived and validated server-side; a
#     stale token gets a toast, never "the most recent thing".
#
# Complete callback payloads must stay ≤64 bytes (Bot API limit);
# utils/keyboards.py asserts this when building buttons.

# --- navigation (stateless) ---------------------------------------------------
CB_START: str = "nav:start"          # legacy alias of nav:home
CB_HOME: str = "nav:home"
CB_SEARCH: str = "nav:search"        # new: one-tap Search music
CB_INSTAGRAM: str = "nav:ig"         # now opens the input prompt directly
CB_INSTAGRAM_DOWNLOAD: str = "nav:ig:dl"   # legacy alias -> same
CB_MUSIC: str = "nav:music"          # legacy alias -> Search Music prompt
CB_MUSIC_SPOTIFY: str = "nav:music:spotify"  # legacy alias -> same
CB_PINTEREST: str = "nav:pin"
CB_YOUTUBE: str = "nav:yt"           # now opens the input prompt directly
CB_YOUTUBE_DOWNLOAD: str = "nav:yt:dl"   # legacy alias -> same (no forced format)
CB_YOUTUBE_MP3: str = "nav:yt:mp3"       # legacy alias -> same (no forced format)
CB_AI: str = "nav:ai"                # now opens AI Chat directly
CB_AI_CHAT: str = "nav:ai:chat"      # legacy alias -> same
CB_AI_TTI: str = "nav:ai:ttI"        # RETIRED: defensive stale handler only
CB_TASKS: str = "nav:tasks"          # new: task list view
CB_HELP: str = "nav:help"            # new: help page
CB_LIBRARY: str = "nav:library"      # new: My music view (data-driven card)

# --- search (spec §5) ----------------------------------------------------------
# New tokenized cancel; the pre-token 8-hex `srx:c:` payload stays
# accepted as a legacy alias (pattern below matches both).
SEARCH_CANCEL_CALLBACK_PATTERN: str = r"^(?:search:cancel|srx:c):([0-9a-f]{8})$"
SEARCH_AGAIN_CALLBACK_PATTERN: str = r"^search:again:([0-9a-f]{8})$"

# --- track cards (spec §5.3, §5.6) ---------------------------------------------
# Actions with a results token + index (in-chat carousel, owner-checked):
#   song:dl:<token>:<i>  song:prev:<token>:<i>  song:prevcard:..  song:next:..
# Shared inline track tokens carry NO index (the card IS the track):
#   song:dl:<token>  song:prev:<token>
# Groups: (1) action, (2) 8-hex token, (3) optional 1-based index.
SONG_ACTION_CALLBACK_PATTERN: str = r"^song:(dl|prev|prevcard|next):([0-9a-f]{8})(?::(\d+))?$"
# Pre-token legacy payloads (cards sent before this release): index only,
# small numbers (0..99). New token payloads are exactly 8 hex chars, so
# the two patterns never overlap. Legacy taps are unresolvable by design
# -> stale toast (spec §7, §16).
SONG_ACTION_LEGACY_PATTERN: str = r"^song:(dl|lyr|prev):(\d{1,2})$"

# --- YouTube format picker (spec §3.2) ------------------------------------------
# yt:fmt:<token>:<fmt> — the token names the exact URL, so two pickers can
# coexist and a new link never invalidates another picker.
YT_FMT_CALLBACK_PATTERN: str = r"^yt:fmt:([0-9a-f]{8}):(720|360|mp3)$"
YT_CANCEL_CALLBACK_PATTERN: str = r"^yt:cancel:([0-9a-f]{8})$"
# Legacy no-token payloads: cannot be resolved to a specific URL -> toast.
YT_FMT_LEGACY_PATTERN: str = r"^yt:fmt:(720|360|mp3)$"

# --- music library, UX v3 (plan §12.3) ---------------------------------------
# Stateless menu destinations (M01) — no token, re-read the DB each tap:
#   lib:latest  lib:search  lib:often  lib:browse
# M04 sort rows (stateless — the sort is the whole identity):
LIB_SORT_CALLBACK_PATTERN: str = r"^lib:sort:(recent|added|az)$"
#
# Browse-family list paging (stateless: source+sort+page fully identify
# the page) — groups: (1) source, (2) page:
LIB_PAGE_CALLBACK_PATTERN: str = r"^lib:page:(latest|often|recent|added|az):(\d+)$"
# Search results paging (tokenized: the token freezes the query's result
# set — the query itself never fits a 64-byte payload) — (1) token, (2) page:
LIB_SEARCH_PAGE_CALLBACK_PATTERN: str = r"^lib:spg:([0-9a-f]{8}):(\d+)$"
# List-row actions — T names a frozen list-page snapshot, i the 1-based
# row: lib:get (▶ i, re-send) · lib:more (⋯ i, track detail).
LIB_ROW_CALLBACK_PATTERN: str = r"^lib:(get|more):([0-9a-f]{8}):(\d+)$"
# Detail actions — D names a frozen detail snapshot (the card IS the
# track, so no index): dl re-send · pv preview · rm show confirm ·
# rmc execute remove · keep back to detail · back to origin list.
# "Open on Spotify" is a URL button (no payload, survives restarts).
LIB_DETAIL_CALLBACK_PATTERN: str = r"^lib:(dl|pv|rm|rmc|keep|back):([0-9a-f]{8})$"
# Library search conversation state entry/exit (exact payloads):
LIB_SEARCH_START_CALLBACK: str = "lib:search"   # M01 → M03 (state entry)
LIB_SEARCH_NEW_CALLBACK: str = "lib:scn"        # M06 → M03 (re-entry)
LIB_SEARCH_CANCEL_CALLBACK: str = "lib:scx"     # M03 → M01 (state exit)
#
# Legacy v2 payloads (cards sent while the v2 UX was live) — the old
# actions and the bare-number page id can no longer be resolved against
# a v3 snapshot: defensive stale toast, same as the song-card legacy.
LIB_LEGACY_ACTION_CALLBACK_PATTERN: str = r"^lib:(dl|prev|rm):([0-9a-f]{8}):(\d+)$"
LIB_LEGACY_PAGE_CALLBACK_PATTERN: str = r"^lib:page:(\d+)$"

# --- RadioJavan chat, cycle 002 (plan §6 U1) --------------------------------
# Stateless menu entry, stateless feed fetch (the upstream page is part of
# the identity, validated 1..RJ_MAX_PAGE before any call), then tokenized
# paging and row actions. `rj:search` / `rj:newsearch` enter the typed
# search state (U3); `rj:sxc` is its ✖ Cancel and `rj:results` pages the
# frozen result set.
RJ_MENU_CALLBACK: str = "rj:menu"
RJ_SEARCH_CALLBACK: str = "rj:search"
RJ_SEARCH_NEW_CALLBACK: str = "rj:newsearch"
# The prompt's Cancel uses its own prefix (not `rj:search:cancel`):
# callback patterns are matched with `re.match`, so any payload extending
# `rj:search` would be swallowed by the entry handler.
RJ_SEARCH_CANCEL_CALLBACK: str = "rj:sxc"
# T names a frozen search snapshot (full 10/10/10 groups), n the local
# results page: re-renders from the freeze, never a second upstream call.
RJ_SEARCH_RESULTS_CALLBACK_PATTERN: str = r"^rj:results:([0-9a-f]{8}):(\d+)$"
RJ_FEED_CALLBACK_PATTERN: str = r"^rj:feed:(featured|trending|popular):(\d+)$"
RJ_PAGE_CALLBACK_PATTERN: str = r"^rj:page:([0-9a-f]{8}):(\d+)$"
RJ_MORE_CALLBACK_PATTERN: str = r"^rj:more:([0-9a-f]{8})$"
# T names a frozen list-page snapshot (feed, artist or playlist), i the
# 1-based row of the rendered local page: rj:row (▶ i, play) and
# rj:d (⋯ i, open the song card). rj:d is a frozen-page index, never a
# detail token — it mints the detail snapshot it opens.
RJ_ROW_CALLBACK_PATTERN: str = r"^rj:row:([0-9a-f]{8}):(\d+)$"
RJ_DETAIL_OPEN_CALLBACK_PATTERN: str = r"^rj:d:([0-9a-f]{8}):(\d+)$"
# Detail-card actions — D names a frozen detail snapshot (the card IS the
# song, so no index): play / save / back to the origin snapshot.
RJ_DETAIL_CALLBACK_PATTERN: str = r"^rj:(play|save|back):([0-9a-f]{8})$"
# Entity cards (cycle 002 U2): the token names one artist or one public
# playlist snapshot minted by the detail Artist key (search mints more in
# U3). No index form — a token names exactly one entity.
RJ_ARTIST_CALLBACK_PATTERN: str = r"^rj:ar:([0-9a-f]{8})$"
RJ_PLAYLIST_CALLBACK_PATTERN: str = r"^rj:pl:([0-9a-f]{8})$"

# --- X/Twitter GIF packs, cycle 003 (plan §6 U1/U2) --------------------------
# Stateless pack menu, exact payloads, then digit-only action payloads.
# Pack id 0 means the implicit **Unsorted** bucket at this boundary.
GIF_MENU_CALLBACK: str = "gif:menu"
GIF_CANCEL_CALLBACK: str = "gif:cx"
GIF_PACK_OPEN_PATTERN: str = r"^gif:p:(\d+)$"
# pack id, before_gif_id (keyset cursor; 0 = newest batch)
GIF_SEND_PATTERN: str = r"^gif:s:(\d+):(\d+)$"
# gif id — start the pack-name prompt for one saved GIF
GIF_NEW_PATTERN: str = r"^gif:n:(\d+)$"
# gif id, pack id — file or move one GIF from its own buttons (0 = Unsorted)
GIF_ADD_PATTERN: str = r"^gif:a:(\d+):(\d+)$"
# gif id, picker page — the "More" page beyond the six inline pack keys
GIF_PICK_PATTERN: str = r"^gif:k:(\d+):(\d+)$"
# /gifs menu page (8 packs per page, per R8)
GIF_PACKS_PAGE_PATTERN: str = r"^gif:pl:(\d+)$"
# pack management (plan §6 U3): rename, delete (confirmation first), and
# remove-one-GIF from the delivered animation. The confirm payload is
# registered before the plain delete (and is anchored) so `gif:dc:<id>`
# can never fall through to the `gif:d:<id>` card.
GIF_RENAME_PATTERN: str = r"^gif:r:(\d+)$"
GIF_DELETE_PATTERN: str = r"^gif:d:(\d+)$"
GIF_DELETE_CONFIRM_PATTERN: str = r"^gif:dc:(\d+)$"
GIF_REMOVE_PATTERN: str = r"^gif:x:(\d+)$"
# the pack picker renders this many packs per page (keyboards + handler
# share it so the "More" page and the slice can never drift)
GIF_PICK_PAGE_SIZE: int = 6

# --- tasks (spec §8) -------------------------------------------------------------
TASK_CANCEL_CALLBACK_PATTERN: str = r"^task:cancel:([0-9a-f]{8})$"
TASK_RETRY_CALLBACK_PATTERN: str = r"^task:retry:([0-9a-f]{8})$"
TASK_PAGE_CALLBACK_PATTERN: str = r"^task:page:(\d+)$"

# --- labels (button text lives in utils/copy.py; these are display-only) -------
SEARCH_CANCEL_BUTTON: str = "⏹ Cancel search"  # alias of copy.BTN_SEARCH_CANCEL
BACK_KEYBOARD: str = "Back 🔙"
HOME_KEYBOARD: str = "Home 🏘"
COPY_LINK_BUTTON: str = "📋 Copy link"

# Legacy labels kept for old messages / references.
INSTAGRAM_KEYBOARD: str = "Instagram"
INSTAGRAM_DOWNLOAD_KEYBOARD: str = "Download"
MUSIC_KEYBOARD: str = "Music 🎵"
MUSIC_SPOTIFY_KEYBOARD: str = "Spotify"
PINTEREST_KEYBOARD: str = "Pinterest"
YOUTUBE_KEYBOARD: str = "Youtube 🎞"
YOUTUBE_DOWNLOAD_KEYBOARD: str = "Download as video"
YOUTUBE_MP3_KEYBOARD: str = "Download as mp3"
AI_KEYBOARD: str = "AI 🤖"
AI_CHAT_KEYBOARD: str = "Chat 💬"
AI_TTI_KEYBOARD: str = "Text to image 🖼"
YT_FORMAT_720: str = "🎬 Video (720p)"
YT_FORMAT_360: str = "🎬 Video (360p)"
YT_FORMAT_MP3: str = "🎵 Audio MP3"
SONG_DL_BUTTON: str = "⬇️ Download MP3"
SONG_PREVIEW_BUTTON: str = "🎧 30s Preview"
SONG_LYR_BUTTON: str = "📄 Lyrics"
SONG_SPOTIFY_BUTTON: str = "🔗 Open on Spotify"

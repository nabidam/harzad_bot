// The app's entire user-facing copy (canonical deck, v1 spec §14).
// Pinned by tests (tests/test_08_endpoints.py, tests/test_29_miniapp_music.py)
// — keep these strings byte-identical.

export const COPY = {
  // -- download tab -----------------------------------------------------------
  greet: "Hi there",
  hero: "Paste a link to grab media, or open your saved tracks.",
  urlPlaceholder: "Paste a media link to download it.",
  download: "Download",
  failed: "This download failed. Check the link or try again.",
  expired: "This download link may have expired. Generate a new one to continue.",
  tryAgain: "Try again",
  saveToDevice: "Save to device",
  downloadViaLink: "Download via link",
  openInChat: "Open in chat",
  resultFallbackTitle: "video",
  saveFallbackName: "video.mp4",
  resultChatHint: "A copy was also sent to your chat with the bot.",
  resultAppHint: "This file is delivered by the app. Save it from here.",
  downloadCancelled: "Download cancelled.",
  cancelDownload: "Cancel download",
  cancelling: "Cancelling…",
  modeHint:
    "Browser mode. Open the app from the Telegram menu button for chat delivery and the native save popup.",
  botLink: "https://t.me/harzad_bot",

  // -- chat --------------------------------------------------------------------
  chatWelcome:
    "Ask me a question. I answer each message independently for now, so include any context I need in each message.",
  chatUnavailablePrefix: "Chat is unavailable right now: ",
  emptyReply: "(empty)",
  chatPlaceholder: "Message Harzad…",

  // -- music ---------------------------------------------------------------------
  searchPlaceholder: "Track title or artist…",
  allDays: "All days",
  loadMore: "Load more",
  previewBtn: "30s preview",
  getAgain: "Get again",
  spotify: "Spotify",
  remove: "Remove",
  yesRemove: "Yes, remove",
  keepTrack: "Keep track",
  empty: "No music saved yet.",
  emptyDesc: "Your tracks will appear here automatically when you receive music.",
  oftenEmpty: "Often played",
  oftenEmptyDesc:
    "Your frequently requested tracks will appear here as you listen again.",
  noResultsTitle: "No matching tracks",
  unavailable: "My music is temporarily unavailable.",
  unavailableDesc: "Your library data could not be loaded. Please try again shortly.",
  noAuth: "Open the app from Telegram to see your library.",
  noAuthDesc: "Your music stays private: the library only loads inside Telegram.",
  dayEmpty: "No tracks on this day.",
  dayEmptyDesc: "This day's list is empty.",

  // -- sheet actions -----------------------------------------------------------
  sendingToChat: "Sending to your chat…",
  sent: "Sent to your chat",
  reDownloading: "Re-downloading — I'll send it to your chat when ready.",
  loadingPreview: "Loading preview…",
  previewFailed: "Preview playback failed.",
  working: "Working…",
  removed: "Track removed from My music.",
  removeConfirm: (title: string) =>
    'Remove "' + title + '" from your library? It does not delete previously sent messages.',

  // -- sheet stats ---------------------------------------------------------------
  statDuration: "Duration",
  statRequested: "Requested",
  statLastRequested: "Last requested",
  statAdded: "Added",
  once: "once",

  // -- player (v2 §5.2) ----------------------------------------------------------
  play: "Play",
  playerFullTrack: "Full track",
  streamDegraded: "30s preview · full source unavailable",
  streamUnavailableHint:
    'Full playback unavailable — "Get again" restores it from your chat.',
  shuffle: "Shuffle",
  repeatOff: "Repeat off",
  repeatAll: "Repeat all",
  repeatOne: "Repeat one",

  // -- download options (v2 §4.3) --------------------------------------------
  dlQuality: "Quality",
  targetVideo1080: "1080p",
  targetVideo720: "720p",
  targetVideo480: "480p",
  targetVideo360: "360p",
  targetAudio: "Audio",
  targetDefault: "Default",

  // -- download options, per-video (probe-driven, v2 §4.3 extension) ---------
  dlType: "Video or audio",
  dlVideo: "Video",
  dlAudio: "Audio",
  dlHeights: "Resolution",
  dlSubtitles: "Subtitles",
  dlFetching: "Fetching options…",
  probeFailedHint:
    "Couldn't fetch the options for this link — it will download with the default quality.",

  // -- tags & playlists (v2 §5.3) ---------------------------------------------
  playlistsView: "Playlists",
  playlistsEmpty: "No playlists yet.",
  playlistsEmptyDesc: "Create a playlist to group your tracks.",
  playlistEmpty: "Nothing in this playlist yet.",
  playlistEmptyDesc: 'Open any track and use "Add to playlist".',
  newPlaylist: "New playlist",
  namePlaceholder: "Name…",
  renamePlaylist: "Rename",
  deletePlaylist: "Delete",
  addToPlaylist: "Add to playlist",
  addedToPlaylist: (name: string) => "Added to " + name + ".",
  alreadyInPlaylist: "Already in this playlist.",
  playlistCreated: "Playlist created.",
  playlistRenamed: "Playlist renamed.",
  playlistDeleted: "Playlist deleted.",
  deletePlaylistQ: (name: string) =>
    'Delete "' + name + '"? Your tracks stay in your library.',
  tagsLabel: "Tags",
  tagAdd: "New tag",
  tagPlaceholder: "Tag name…",
  tagAdded: "Tag added.",
  tagUnlinked: "Tag removed.",
  tagCreated: "Tag created.",
  tagExists: "Tag already exists.",
  tagDeleted: "Tag deleted.",
  noTags: "No tags yet.",
  deleteTagQ: (name: string) =>
    'Delete tag "' + name + '"? It is removed from every track.',
  selCount: (n: number) => n + " selected",
  addedManyToPlaylist: (n: number, name: string) =>
    n + " added to " + name + ".",
  removedFromPlaylist: (n: number) => n + " removed from this playlist.",
  removeFailed: "Couldn't remove from the playlist.",

  // -- RadioJavan (cycle 001) ---------------------------------------------------
  rjTitle: "RadioJavan",
  rjEntryDesc: "Browse RadioJavan and save songs",
  rjBack: "Back to Harzad",
  rjFeeds: "RadioJavan feeds",
  rjFeatured: "Featured",
  rjTrending: "Trending",
  rjPopular: "Popular",
  rjEmptyTitle: "Nothing here yet",
  rjEmptyDesc: "This feed came back empty. Refresh to check again.",
  rjErrorTitle: "Couldn't load RadioJavan",
  rjErrorDesc: "RadioJavan is unavailable right now. Try again.",
  rjRefresh: "Refresh",
  rjRetry: "Retry",
  rjSearchLabel: "Search RadioJavan",
  rjSearchPlaceholder: "Songs, artists, playlists…",
  rjSearchClear: "Clear search",
  rjSongs: "Songs",
  rjArtists: "Artists",
  rjPlaylists: "Playlists",
  rjNoMatchesDesc: "Try a different spelling, or browse the feeds.",
  rjNoMatches: (q: string) => "No matches for \u201c" + q + "\u201d",
  rjFollowers: (n: number) =>
    n.toLocaleString("en-US") + (n === 1 ? " follower" : " followers"),
  rjTracksCount: (n: number) => n.toLocaleString("en-US") + (n === 1 ? " track" : " tracks"),
  rjPlay: "Play",
  rjMoreAbout: (title: string, artist: string) =>
    "More about " + title + (artist ? " by " + artist : ""),
  rjSave: "Save to My music",
  rjSaving: "Saving…",
  rjSaved: "Saved",
  rjSavedToast: "Saved to My music.",
  rjSaveError: "Couldn't save this track. Try again.",
  rjSaveNeedsTelegram: "Open Harzad in Telegram to save tracks.",
  rjAddToMyMusic: "Add to My music",
  rjAlreadySaving: "Already saving — check My music in a moment.",
  rjSource: "RadioJavan",
  rjLyrics: "Lyrics",
  rjDetailError: "Couldn't load this track. Try again.",
  rjClose: "Close",
  rjBackResults: "Back to results",
};

/** Job states, the bot's status vocabulary (spec §12.2). */
export const STATE_LABEL: Record<string, string> = {
  starting: "Checking link…",
  extracting: "Getting media details…",
  downloading: "Downloading…",
  sending: "Sending to chat…",
  done: "Ready",
  cancelled: "Cancelled",
};

/** Re-download ladder states (utils/resend.py). */
export const RESEND_LABEL: Record<string, string> = {
  resolving: "Looking up the track…",
  downloading: "Downloading…",
  sending: "Sending to chat…",
};

export function fmtElapsed(s: number): string {
  if (s < 60) return s + "s";
  return Math.floor(s / 60) + "m " + String(s % 60).padStart(2, "0") + "s";
}

export function trackWord(n: number): string {
  return n === 1 ? "track" : "tracks";
}

/** No tracks matched <q> — spec-deck tail is pinned. */
export function noResultsDesc(q: string): string {
  return 'No tracks matched "' + q + '". Try another title or artist name.';
}

/** Mirrors utils.library.relative_time (the API timestamps carry the
 * server's UTC offset, so the device timezone parses the same instant). */
export function relTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const s = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
  if (s < 60) return "just now";
  const m = Math.floor(s / 60);
  if (m < 60) return m + " min ago";
  const h = Math.floor(m / 60);
  if (h < 24) return h + " h ago";
  return Math.floor(h / 24) + " d ago";
}

// Shapes of the Mini App API (web/app.py). The server is the source of
// truth; these mirror its JSON exactly.

export interface User {
  id: number;
  first_name: string;
  last_name: string;
  username: string;
}

export interface Job {
  id: string;
  state: string; // starting | extracting | downloading | sending | done | cancelled | error
  url: string;
  title?: string;
  file_name?: string;
  file_url?: string;
  file_id?: string | null;
  file_size_mb?: number;
  options?: {
    target?: string; // legacy label (chat flow, older builds)
    mode?: "video" | "audio"; // per-video probe selection (v2 §4.3 ext)
    height?: number | null; // video mode only
    subtitles?: boolean; // video mode only
  } | null; // echoed from the request (v2 §4.3)
  error?: string;
}

export interface DayEntry {
  day: string; // YYYY-MM-DD
  label: string; // "Today" | "Yesterday" | date
  count: number;
}

export interface Track {
  track_key: string;
  title: string;
  artist: string;
  album?: string;
  duration?: string | null; // "3:42"
  duration_sec?: number | null;
  has_cover: boolean;
  has_stream: boolean; // the row still carries a Telegram file_id (v2 §5.2)
  /** "catalog" rows stream from their provider; "library" rows play
   * through the Telegram file proxy. A saved RJ row is a library row. */
  origin?: "catalog" | "library";
  tags?: string[]; // the track's tag names, A->Z (v2 §4.2)
  spotify_url?: string | null;
  source?: string;
  /** Provider-supplied cover URL (RadioJavan catalog rows). Library rows
   * leave it unset and use the authenticated cover proxy instead. */
  cover_url?: string | null;
  request_count: number;
  added_on?: string | null;
  last_requested?: string | null;
}

/** One RadioJavan catalog row (web/rj_client.py `rj_item`). */
export interface RjItem {
  id: string;
  title: string;
  artist: string;
  album?: string | null;
  duration_sec?: number | null;
  cover_url?: string | null;
  permalink?: string | null;
  share_url?: string | null;
}

export interface RjBrowse {
  feed: string;
  page: number;
  items: RjItem[];
}

export interface RjArtistLite {
  name: string;
  photo?: string | null;
  followers?: number | null;
}

export interface RjPlaylistLite {
  id: string;
  title: string;
  owner?: string | null;
  count?: number | null;
  followers?: number | null;
  cover_url?: string | null;
}

export interface RjSearch {
  query: string;
  songs: RjItem[];
  artists: RjArtistLite[];
  playlists: RjPlaylistLite[];
}

export interface RjSongDetail {
  item: RjItem;
  saved: boolean;
  lyric?: string | null;
}

export interface RjArtist {
  name: string;
  photo?: string | null;
  followers?: number | null;
  songs: RjItem[];
}

export interface RjPlaylist {
  id: string;
  title: string;
  owner?: string | null;
  count?: number | null;
  followers?: number | null;
  cover_url?: string | null;
  items: RjItem[];
}

export interface RjSaveJob {
  state: "downloading" | "sending" | "done" | "error";
  track_key?: string | null;
  error?: string | null;
}

export interface LibraryPage {
  view: string;
  sort?: string | null;
  query?: string;
  day?: string | null;
  days?: DayEntry[] | null;
  page: number;
  pages: number;
  total: number;
  tracks: Track[];
}

export interface ResendResult {
  state: "sent" | "queued" | string;
  via?: string;
}

export interface Tag {
  id: number;
  name: string;
  count: number; // linked tracks
}

export interface Playlist {
  id: number;
  name: string;
  count: number;
  created_on?: string | null;
  updated_on?: string | null;
}

export interface ResendStatus {
  state: "resolving" | "downloading" | "sending" | "sent" | "failed" | string;
  error?: string | null;
}

export interface AuthResult {
  user: User | null;
  anonymous?: boolean;
}

export interface ChatResult {
  reply?: string;
}

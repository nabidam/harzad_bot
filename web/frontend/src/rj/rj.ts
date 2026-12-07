// RadioJavan page mapping (cycle 001 U1).
//
// The server normalizes the upstream row (RjItem); this module turns one
// item into the SPA's Track shape so the existing player, player bar and
// Now Playing sheet work unchanged. Kept pure so vitest can pin the
// mapping without a DOM or a network.

import type { RjItem, Track } from "../api/types";

/** "4:26" — mirrors utils.library.duration_fmt (floor, minutes unbounded,
 * empty for 0), so an RJ page row and its saved My-music row agree. */
export function fmtDuration(sec: number | null | undefined): string | null {
  if (sec == null || !isFinite(sec) || sec <= 0) return null;
  const total = Math.floor(sec);
  const m = Math.floor(total / 60);
  const s = total % 60;
  return m + ":" + String(s).padStart(2, "0");
}

export function rjTrack(item: RjItem): Track {
  return {
    track_key: "rj:" + item.id,
    title: item.title,
    artist: item.artist,
    album: item.album ?? undefined,
    duration: fmtDuration(item.duration_sec),
    duration_sec: item.duration_sec ?? null,
    has_cover: !!item.cover_url,
    // playback crosses /api/rj/stream/<id>; no library row is required
    has_stream: true,
    source: "radiojavan",
    origin: "catalog",
    cover_url: item.cover_url
      ? "/api/rj/cover/" + encodeURIComponent(item.id)
      : null,
    request_count: 0,
  };
}

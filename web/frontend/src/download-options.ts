// Download options (v2 spec §4.3 / §5.3).
//
// Per-video options (supersedes the static chip row, user decision
// 2026-11-28): for a YouTube URL the SPA probes the video first
// (POST /api/jobs/probe) and offers what THIS video actually has —
// video/audio mode, mp4 heights, subtitles — sending the selection as
// `options.{mode,height,subtitles}` on POST /api/jobs. The server maps
// it to yt-dlp formats; the client never sends a raw format string.
//
// The legacy `target` labels (TARGETS/buildOptions) stay exported:
// they remain valid server-side (chat flow, older builds) and are
// pinned by tests.
//
// Pure + node-testable (spec §8 "download-options mapping").
export const TARGETS = [
  "video_1080",
  "video_720",
  "video_480",
  "video_360",
  "audio_best",
  "default",
] as const;

export type Target = (typeof TARGETS)[number];

export const DEFAULT_TARGET: Target = "default";

export const LS_KEY = "harzad_dl_target";

/** The YouTube host set, byte-for-byte the server's authority rule. */
const YOUTUBE_HOSTS = new Set([
  "youtube.com",
  "www.youtube.com",
  "m.youtube.com",
  "music.youtube.com",
  "youtu.be",
]);

export function isYoutubeUrl(url: string): boolean {
  let host = "";
  try {
    host = new URL(url, "https://x").hostname.toLowerCase();
  } catch {
    return false;
  }
  return YOUTUBE_HOSTS.has(host);
}

/** Validated localStorage read: anything not in TARGETS (corruption, an
 * old build's value) falls back to the default — never sends garbage. */
export function loadTarget(): Target {
  try {
    const v = localStorage.getItem(LS_KEY);
    if (v && (TARGETS as readonly string[]).includes(v)) return v as Target;
  } catch {
    /* storage unavailable (private mode) — default */
  }
  return DEFAULT_TARGET;
}

export function saveTarget(t: Target): void {
  try {
    localStorage.setItem(LS_KEY, t);
  } catch {
    /* non-fatal */
  }
}

/** The `options` body for POST /api/jobs, or undefined (v1 request shape)
 * when there is nothing to send: non-YouTube URL, or a target the client
 * does not recognize (defensive — the server would 400 it). */
export function buildOptions(
  url: string,
  target: string,
): { target: string } | undefined {
  if (!isYoutubeUrl(url)) return undefined;
  if (!(TARGETS as readonly string[]).includes(target)) return undefined;
  return { target };
}

// ---- per-video options (probe-driven) ---------------------------------------

export type DlMode = "video" | "audio";

/** The condensed per-video capability from POST /api/jobs/probe. */
export interface ProbeResult {
  title: string | null;
  duration: number | null;
  thumbnail: string | null;
  video_heights: number[]; // mp4 heights the video offers, high → low
  audio: boolean; // an m4a audio stream exists
  subtitles: string[]; // subtitle languages offered (manual + auto)
}

/** The user's selection for a probed video. */
export interface DlSelection {
  mode: DlMode;
  height: number; // only read when mode === "video"
  subtitles: boolean; // only read when mode === "video"
}

export const MODES: readonly DlMode[] = ["video", "audio"] as const;

export const MODE_LS_KEY = "harzad_dl_mode";
export const HEIGHT_LS_KEY = "harzad_dl_height";

/** The v1-equivalent fallback when the probe never succeeded: 720p mp4,
 * no subtitles (exactly the server default). */
export function defaultSelection(): DlSelection {
  return { mode: "video", height: 720, subtitles: false };
}

export function loadMode(): DlMode {
  try {
    const v = localStorage.getItem(MODE_LS_KEY);
    if (v === "video" || v === "audio") return v;
  } catch {
    /* private mode — default */
  }
  return "video";
}

export function saveMode(m: DlMode): void {
  try {
    localStorage.setItem(MODE_LS_KEY, m);
  } catch {
    /* non-fatal */
  }
}

export function loadHeight(): number | null {
  try {
    const v = localStorage.getItem(HEIGHT_LS_KEY);
    if (v) {
      const n = Number(v);
      if (Number.isInteger(n) && n > 0) return n;
    }
  } catch {
    /* private mode — no memory */
  }
  return null;
}

export function saveHeight(h: number): void {
  try {
    localStorage.setItem(HEIGHT_LS_KEY, String(h));
  } catch {
    /* non-fatal */
  }
}

/** Which height to select for a probe: the remembered one when the video
 * still offers it, else the highest offered, else the 720 fallback
 * (used only when the video offers no mp4 heights at all — in that case
 * the UI has already forced audio mode). */
export function pickHeight(
  probe: Pick<ProbeResult, "video_heights">,
  remembered: number | null,
): number {
  const hs = probe.video_heights;
  if (remembered !== null && hs.includes(remembered)) return remembered;
  if (hs.length > 0) return hs[0];
  return 720;
}

/** Which mode to actually use: the remembered one, unless the video does
 * not offer it (no mp4 video -> audio; no m4a audio -> video). */
export function effectiveMode(
  probe: Pick<ProbeResult, "video_heights" | "audio">,
  wanted: DlMode,
): DlMode {
  if (wanted === "video" && probe.video_heights.length === 0) return "audio";
  if (wanted === "audio" && !probe.audio) return "video";
  return wanted;
}

/** The `options` body for a probed selection, or undefined when there is
 * nothing to send (non-YouTube URL -> the v1 request shape). The height
 * is dropped when it is not in the probed set (defensive: the server
 * 400s unknown heights). */
export function buildProbeOptions(
  url: string,
  sel: DlSelection,
  probe?: Pick<ProbeResult, "video_heights"> | null,
): { mode: DlMode; height?: number; subtitles?: boolean } | undefined {
  if (!isYoutubeUrl(url)) return undefined;
  if (sel.mode === "audio") return { mode: "audio" };
  const ok = probe ? probe.video_heights.includes(sel.height) : true;
  return {
    mode: "video",
    height: ok ? sel.height : undefined,
    subtitles: sel.subtitles || undefined,
  };
}

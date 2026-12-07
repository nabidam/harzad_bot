// The RadioJavan page (/radiojavan) — cycle 001 U1: browse -> play.
//
// Own header, feed chips, three-column grid; no bottom tab bar. The mini
// player and Now Playing sheet are the app's existing components, driven
// by a page-local usePlayer instance. In-page navigation is client state
// only; a reload always lands back on /radiojavan.
import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { api, withInit } from "../api/client";
import type { RjBrowse, Track } from "../api/types";
import { Cover } from "../components/cover";
import { PlayerBar } from "../components/player-bar";
import { NowPlaying } from "../components/now-playing";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { haptic } from "../theme";
import { usePlayer } from "../use-player";
import { rjTrack } from "./rj";

const FEEDS = ["featured", "trending", "popular"] as const;
type Feed = (typeof FEEDS)[number];

const FEED_LABEL: Record<Feed, string> = {
  featured: COPY.rjFeatured,
  trending: COPY.rjTrending,
  popular: COPY.rjPopular,
};

type Phase = "loading" | "ready" | "empty" | "error";

function SkeletonGrid() {
  return (
    <div className="grid" aria-hidden="true">
      {Array.from({ length: 6 }, (_, i) => (
        <div className="tile skel" key={i}>
          <div className="sk coverwrap" />
          <div className="sk sk-l1" />
          <div className="sk sk-l2" />
        </div>
      ))}
    </div>
  );
}

export function RadioJavanPage() {
  const [feed, setFeed] = useState<Feed>("trending");
  const [tracks, setTracks] = useState<Track[]>([]);
  const [phase, setPhase] = useState<Phase>("loading");
  const [toastMsg, setToastMsg] = useState("");
  const [toastShow, setToastShow] = useState(false);
  const toastTimer = useRef<number | null>(null);
  const requestId = useRef(0);

  const showToast = useCallback((msg: string, ms = 2600) => {
    setToastMsg(msg);
    setToastShow(true);
    if (toastTimer.current) window.clearTimeout(toastTimer.current);
    toastTimer.current = window.setTimeout(() => setToastShow(false), ms);
  }, []);

  const player = usePlayer(showToast);
  const playerRef = useRef(player);
  useEffect(() => {
    playerRef.current = player;
  });

  const load = useCallback(async (next: Feed) => {
    const mine = ++requestId.current;
    setPhase("loading");
    try {
      const data = await api<RjBrowse>(
        withInit("/api/rj/browse?feed=" + next + "&page=1"),
      );
      if (mine !== requestId.current) return;
      const mapped = data.items.map(rjTrack);
      setTracks(mapped);
      setPhase(mapped.length ? "ready" : "empty");
    } catch {
      if (mine !== requestId.current) return;
      setTracks([]);
      setPhase("error");
    }
  }, []);

  useEffect(() => {
    void load(feed);
  }, [feed, load]);

  // Escape closes the top-most sheet on this page (the page has no track
  // sheet in U1, so Now Playing is the only one).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && playerRef.current.nowPlayingOpen) {
        playerRef.current.closeNowPlaying();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  const open = (index: number) => {
    if (!tracks[index]) return;
    haptic("light");
    player.playFromTracks(tracks, index);
  };

  return (
    <>
      <div className="app rj-app">
        <header className="rj-hdr">
          <a className="rj-back" href="/" aria-label={COPY.rjBack}>
            <Icon name="chevron-left" />
          </a>
          <h1>{COPY.rjTitle}</h1>
          <span className="rj-badge">RJ</span>
        </header>

        <nav className="chipbar rj-feeds" aria-label={COPY.rjFeeds}>
          <div className="chips">
            {FEEDS.map((f) => (
              <button
                key={f}
                type="button"
                className={"chip" + (f === feed ? " active" : "")}
                aria-pressed={f === feed}
                onClick={() => {
                  if (f !== feed) setFeed(f);
                }}
              >
                {FEED_LABEL[f]}
              </button>
            ))}
          </div>
        </nav>

        <main className="rj-main">
          {phase === "loading" && <SkeletonGrid />}

          {phase === "ready" && (
            <div className="grid">
              {tracks.map((track, i) => (
                <div
                  className="tile"
                  key={track.track_key}
                  style={{ "--i": Math.min(i, 12) } as CSSProperties}
                  role="button"
                  tabIndex={0}
                  aria-label={
                    "Play " + track.title +
                    (track.artist ? " by " + track.artist : "")
                  }
                  onClick={() => open(i)}
                  onKeyDown={(e) => {
                    if (e.key !== "Enter" && e.key !== " ") return;
                    e.preventDefault();
                    open(i);
                  }}
                >
                  <div className="coverwrap">
                    <Cover track={track} />
                    {track.duration ? (
                      <span className="dur num">{track.duration}</span>
                    ) : null}
                  </div>
                  <div className="tt" dir="auto">{track.title}</div>
                  <div className="ta" dir="auto">{track.artist}</div>
                </div>
              ))}
            </div>
          )}

          {(phase === "empty" || phase === "error") && (
            <div className="statebox">
              <div
                className={"state-ico " + (phase === "error" ? "warn" : "soft")}
              >
                <Icon name={phase === "error" ? "cloud-off" : "music"} />
              </div>
              <div className="state-t">
                {phase === "error" ? COPY.rjErrorTitle : COPY.rjEmptyTitle}
              </div>
              <div className="state-d">
                {phase === "error" ? COPY.rjErrorDesc : COPY.rjEmptyDesc}
              </div>
              <button className="btn" type="button" onClick={() => void load(feed)}>
                {phase === "error" ? COPY.rjRetry : COPY.rjRefresh}
              </button>
            </div>
          )}
        </main>

        <PlayerBar
          track={player.track}
          mode={player.mode}
          playing={player.playing}
          onToggle={player.toggle}
          onOpen={player.openNowPlaying}
        />
      </div>

      {player.nowPlayingOpen && player.track && <NowPlaying p={player} />}

      <div
        className={"toast" + (toastShow ? " show" : "")}
        role="status"
        aria-live="polite"
      >{toastMsg}</div>
    </>
  );
}

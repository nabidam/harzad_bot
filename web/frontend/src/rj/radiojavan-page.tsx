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
  type FormEvent,
} from "react";
import { api, withInit } from "../api/client";
import type { RjBrowse, Track } from "../api/types";
import { PlayerBar } from "../components/player-bar";
import { NowPlaying } from "../components/now-playing";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { haptic } from "../theme";
import { usePlayer } from "../use-player";
import { rjTrack } from "./rj";
import { ArtistView } from "./artist";
import { PlaylistView } from "./playlist";
import { SearchResults } from "./search";
import { SongSheet } from "./song-sheet";
import { RjTile, SkeletonGrid } from "./tile";

const FEEDS = ["featured", "trending", "popular"] as const;
type Feed = (typeof FEEDS)[number];

const FEED_LABEL: Record<Feed, string> = {
  featured: COPY.rjFeatured,
  trending: COPY.rjTrending,
  popular: COPY.rjPopular,
};

type Phase = "loading" | "ready" | "empty" | "error";

type View =
  | { kind: "artist"; name: string }
  | { kind: "playlist"; id: string; title: string };

export function RadioJavanPage() {
  const [feed, setFeed] = useState<Feed>("trending");
  const [tracks, setTracks] = useState<Track[]>([]);
  const [phase, setPhase] = useState<Phase>("loading");
  const [input, setInput] = useState("");
  const [query, setQuery] = useState("");
  const [song, setSong] = useState<{ tracks: Track[]; index: number } | null>(
    null,
  );
  const [view, setView] = useState<View | null>(null);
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

  // Escape closes the top-most sheet: the song sheet first, then Now
  // Playing. With nothing open it does nothing (leaving the page is the
  // header's back link).
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      if (song) {
        setSong(null);
      } else if (playerRef.current.nowPlayingOpen) {
        playerRef.current.closeNowPlaying();
      } else if (view) {
        setView(null);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [song, view]);

  useEffect(() => {
    return () => {
      if (toastTimer.current) window.clearTimeout(toastTimer.current);
    };
  }, []);

  const openSong = (list: Track[], index: number) => {
    if (!list[index]) return;
    haptic("light");
    setSong({ tracks: list, index });
  };

  // KJ5: a tile plays at once, with that visible list as the queue. The
  // anonymous path is guarded in RjTile (it hands over to `openSong`).
  const playTracks = (list: Track[], index: number) => {
    if (!list[index]) return;
    haptic("light");
    player.playFromTracks(list, index);
  };

  const submitSearch = (e: FormEvent) => {
    e.preventDefault();
    const q = input.trim();
    if (!q) {
      setQuery("");
      return;
    }
    haptic("light");
    setQuery(q);
  };

  const clearSearch = () => {
    setInput("");
    setQuery("");
  };

  return (
    <>
      <div className="app rj-app">
        <header className="rj-hdr">
          {view ? (
            <button
              className="rj-back"
              type="button"
              aria-label={COPY.rjBackResults}
              onClick={() => setView(null)}
            >
              <Icon name="chevron-left" />
            </button>
          ) : (
            <a className="rj-back" href="/" aria-label={COPY.rjBack}>
              <Icon name="chevron-left" />
            </a>
          )}
          <h1>{COPY.rjTitle}</h1>
          <span className="rj-badge">RJ</span>
        </header>

        {!view && (
          <form className="rj-searchrow" role="search" onSubmit={submitSearch}>
            <div className="urlrow">
              <Icon name="search" />
              <input
                type="search"
                aria-label={COPY.rjSearchLabel}
                placeholder={COPY.rjSearchPlaceholder}
                autoComplete="off"
                enterKeyHint="search"
                value={input}
                onChange={(e) => setInput(e.target.value)}
              />
              {(input || query) && (
                <button
                  type="button"
                  className="rj-searchclear"
                  aria-label={COPY.rjSearchClear}
                  onClick={clearSearch}
                >
                  <Icon name="x" />
                </button>
              )}
            </div>
          </form>
        )}

        {!query && !view && (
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
        )}

        <main className="rj-main">
          {view ? (
            view.kind === "artist" ? (
              <ArtistView
                name={view.name}
                onOpenSong={playTracks}
                onMore={openSong}
              />
            ) : (
              <PlaylistView
                id={view.id}
                title={view.title}
                onOpenSong={playTracks}
                onMore={openSong}
              />
            )
          ) : query ? (
            <SearchResults
              query={query}
              onOpen={playTracks}
              onMore={openSong}
              onOpenArtist={(name) => {
                haptic("light");
                setView({ kind: "artist", name });
              }}
              onOpenPlaylist={(id, title) => {
                haptic("light");
                setView({ kind: "playlist", id, title });
              }}
              onClear={clearSearch}
            />
          ) : (
            <>
              {phase === "loading" && <SkeletonGrid />}

              {phase === "ready" && (
                <div className="grid">
                  {tracks.map((track, i) => (
                    <RjTile
                      key={track.track_key}
                      track={track}
                      index={i}
                      onPlay={() => playTracks(tracks, i)}
                      onMore={() => openSong(tracks, i)}
                    />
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
            </>
          )}
        </main>

        <PlayerBar
          track={player.track}
          mode={player.mode}
          playing={player.playing}
          onToggle={player.toggle}
          onOpen={player.openNowPlaying}
          onToast={showToast}
        />
      </div>

      {player.nowPlayingOpen && player.track && <NowPlaying p={player} />}

      {song && (
        <SongSheet
          key={song.tracks[song.index].track_key}
          track={song.tracks[song.index]}
          onClose={() => setSong(null)}
          onPlay={() => {
            haptic("light");
            player.playFromTracks(song.tracks, song.index);
            setSong(null);
          }}
          onToast={showToast}
        />
      )}

      <div
        className={"toast" + (toastShow ? " show" : "")}
        role="status"
        aria-live="polite"
      >{toastMsg}</div>
    </>
  );
}

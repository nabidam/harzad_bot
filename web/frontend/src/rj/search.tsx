// Grouped RadioJavan search results (cycle 001 U2).
//
// Songs render as the same playable grid tiles as the feed; artists and
// playlists render as rows. Artist/playlist navigation arrives in U4/U5 —
// until then the rows are information, not dead buttons.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, withInit } from "../api/client";
import type { RjArtistLite, RjPlaylistLite, RjSearch, Track } from "../api/types";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { rjTrack } from "./rj";
import { RjTile } from "./tile";

type Phase = "loading" | "ready" | "empty" | "error";

function Thumb({ src, label }: { src?: string | null; label: string }) {
  const [failed, setFailed] = useState(false);
  if (src && !failed) {
    return (
      <span className="rj-thumb">
        <img alt="" loading="lazy" src={src} onError={() => setFailed(true)} />
      </span>
    );
  }
  return (
    <span className="rj-thumb" aria-hidden="true">
      {(label.trim().charAt(0) || "?").toUpperCase()}
    </span>
  );
}

function ArtistRow({
  artist,
  onOpen,
}: {
  artist: RjArtistLite;
  onOpen: () => void;
}) {
  const followers =
    artist.followers != null ? COPY.rjFollowers(artist.followers) : null;
  return (
    <button className="rj-row" type="button" onClick={onOpen}>
      <Thumb src={artist.photo} label={artist.name} />
      <div className="rj-row-body">
        <div className="rj-row-title" dir="auto">{artist.name}</div>
        {followers && <div className="rj-row-sub">{followers}</div>}
      </div>
      <Icon name="chevron-right" className="rj-row-go" />
    </button>
  );
}

function PlaylistRow({
  playlist,
  onOpen,
}: {
  playlist: RjPlaylistLite;
  onOpen: () => void;
}) {
  const sub = [
    playlist.owner,
    playlist.count != null ? COPY.rjTracksCount(playlist.count) : null,
  ].filter(Boolean).join(" \u00b7 ");
  return (
    <button className="rj-row" type="button" onClick={onOpen}>
      <Thumb src={playlist.cover_url} label={playlist.title} />
      <div className="rj-row-body">
        <div className="rj-row-title" dir="auto">{playlist.title}</div>
        {sub && <div className="rj-row-sub" dir="auto">{sub}</div>}
      </div>
      <Icon name="chevron-right" className="rj-row-go" />
    </button>
  );
}

export function SearchResults({
  query,
  onOpen,
  onMore,
  onOpenArtist,
  onOpenPlaylist,
  onClear,
}: {
  query: string;
  onOpen: (tracks: Track[], index: number) => void;
  onMore: (tracks: Track[], index: number) => void;
  onOpenArtist: (name: string) => void;
  onOpenPlaylist: (id: string, title: string) => void;
  onClear: () => void;
}) {
  const [phase, setPhase] = useState<Phase>("loading");
  const [data, setData] = useState<RjSearch | null>(null);
  const requestId = useRef(0);

  const load = useCallback(async () => {
    const mine = ++requestId.current;
    setPhase("loading");
    try {
      const result = await api<RjSearch>(
        withInit("/api/rj/search?q=" + encodeURIComponent(query)),
      );
      if (mine !== requestId.current) return;
      setData(result);
      const empty = !result.songs.length && !result.artists.length
        && !result.playlists.length;
      setPhase(empty ? "empty" : "ready");
    } catch {
      if (mine !== requestId.current) return;
      setData(null);
      setPhase("error");
    }
  }, [query]);

  useEffect(() => {
    void load();
  }, [load]);

  if (phase === "loading") {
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

  if (phase === "error" || phase === "empty" || !data) {
    return (
      <div className="statebox">
        <div className={"state-ico " + (phase === "error" ? "warn" : "soft")}>
          <Icon name={phase === "error" ? "cloud-off" : "search"} />
        </div>
        <div className="state-t">
          {phase === "error" ? COPY.rjErrorTitle : COPY.rjNoMatches(query)}
        </div>
        <div className="state-d">
          {phase === "error" ? COPY.rjErrorDesc : COPY.rjNoMatchesDesc}
        </div>
        <button
          className="btn"
          type="button"
          onClick={phase === "error" ? () => void load() : onClear}
        >
          {phase === "error" ? COPY.rjRetry : COPY.rjSearchClear}
        </button>
      </div>
    );
  }

  const songs = data.songs.map(rjTrack);

  return (
    <>
      {songs.length > 0 && (
        <section aria-label={COPY.rjSongs}>
          <h2 className="rj-sec">{COPY.rjSongs}</h2>
          <div className="grid">
            {songs.map((track, i) => (
              <RjTile
                key={track.track_key}
                track={track}
                index={i}
                onPlay={() => onOpen(songs, i)}
                onMore={() => onMore(songs, i)}
              />
            ))}
          </div>
        </section>
      )}

      {data.artists.length > 0 && (
        <section aria-label={COPY.rjArtists}>
          <h2 className="rj-sec">{COPY.rjArtists}</h2>
          {data.artists.map((artist) => (
            <ArtistRow
              key={artist.name}
              artist={artist}
              onOpen={() => onOpenArtist(artist.name)}
            />
          ))}
        </section>
      )}

      {data.playlists.length > 0 && (
        <section aria-label={COPY.rjPlaylists}>
          <h2 className="rj-sec">{COPY.rjPlaylists}</h2>
          {data.playlists.map((playlist) => (
            <PlaylistRow
              key={playlist.id}
              playlist={playlist}
              onOpen={() => onOpenPlaylist(playlist.id, playlist.title)}
            />
          ))}
        </section>
      )}
    </>
  );
}

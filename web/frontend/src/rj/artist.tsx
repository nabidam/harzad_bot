// Artist page (cycle 001 U4): hero + the artist's songs.
// In-page view — the page header's chevron closes it and the search query
// is preserved by the page's own state.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, withInit } from "../api/client";
import type { RjArtist, Track } from "../api/types";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { rjTrack } from "./rj";
import { RjTile, SkeletonGrid } from "./tile";

type Phase = "loading" | "ready" | "empty" | "error";

export function ArtistView({
  name,
  onOpenSong,
  onMore,
}: {
  name: string;
  onOpenSong: (tracks: Track[], index: number) => void;
  onMore: (tracks: Track[], index: number) => void;
}) {
  const [data, setData] = useState<RjArtist | null>(null);
  const [phase, setPhase] = useState<Phase>("loading");
  const [photoFailed, setPhotoFailed] = useState(false);
  const requestId = useRef(0);

  const load = useCallback(async () => {
    const mine = ++requestId.current;
    setPhase("loading");
    try {
      const result = await api<RjArtist>(
        withInit("/api/rj/artist?name=" + encodeURIComponent(name)),
      );
      if (mine !== requestId.current) return;
      setData(result);
      setPhase(result.songs.length ? "ready" : "empty");
    } catch {
      if (mine !== requestId.current) return;
      setData(null);
      setPhase("error");
    }
  }, [name]);

  useEffect(() => {
    void load();
  }, [load]);

  const songs = data ? data.songs.map(rjTrack) : [];
  const followers =
    data?.followers != null ? COPY.rjFollowers(data.followers) : "";

  return (
    <>
      <section className="rj-hero" aria-label={data?.name || name}>
        <div className="rj-hero-art">
          {data?.photo && !photoFailed ? (
            <img
              alt=""
              src={data.photo}
              onError={() => setPhotoFailed(true)}
            />
          ) : (
            <span aria-hidden="true">
              {(data?.name || name).trim().charAt(0).toUpperCase()}
            </span>
          )}
        </div>
        <div className="rj-hero-body">
          <h2 dir="auto">{data?.name || name}</h2>
          {followers && <div className="rj-row-sub">{followers}</div>}
        </div>
      </section>

      {phase === "loading" && <SkeletonGrid />}

      {phase === "ready" && (
        <>
          <h2 className="rj-sec">{COPY.rjSongs}</h2>
          <div className="grid">
            {songs.map((track, i) => (
              <RjTile
                key={track.track_key}
                track={track}
                index={i}
                onPlay={() => onOpenSong(songs, i)}
                onMore={() => onMore(songs, i)}
              />
            ))}
          </div>
        </>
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
          <button className="btn" type="button" onClick={() => void load()}>
            {phase === "error" ? COPY.rjRetry : COPY.rjRefresh}
          </button>
        </div>
      )}
    </>
  );
}

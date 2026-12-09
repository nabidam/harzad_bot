// Public playlist page (cycle 001 U5): hero + the ordered track list.
// In-page view — the page header's chevron closes it.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, withInit } from "../api/client";
import type { RjPlaylist, Track } from "../api/types";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { rjTrack } from "./rj";
import { RjTile, SkeletonGrid } from "./tile";

type Phase = "loading" | "ready" | "empty" | "error";

export function PlaylistView({
  id,
  title,
  onOpenSong,
  onMore,
}: {
  id: string;
  title: string;
  onOpenSong: (tracks: Track[], index: number) => void;
  onMore: (tracks: Track[], index: number) => void;
}) {
  const [data, setData] = useState<RjPlaylist | null>(null);
  const [phase, setPhase] = useState<Phase>("loading");
  const [coverFailed, setCoverFailed] = useState(false);
  const requestId = useRef(0);

  const load = useCallback(async () => {
    const mine = ++requestId.current;
    setPhase("loading");
    try {
      const result = await api<RjPlaylist>(
        withInit("/api/rj/playlist/" + encodeURIComponent(id)),
      );
      if (mine !== requestId.current) return;
      setData(result);
      setPhase(result.items.length ? "ready" : "empty");
    } catch {
      if (mine !== requestId.current) return;
      setData(null);
      setPhase("error");
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  const tracks = data ? data.items.map(rjTrack) : [];
  const heading = data?.title || title;
  const sub = [
    data?.owner,
    data?.count != null ? COPY.rjTracksCount(data.count) : null,
  ]
    .filter(Boolean)
    .join(" \u00b7 ");

  return (
    <>
      <section className="rj-hero" aria-label={heading}>
        <div className="rj-hero-art rj-hero-cover">
          {data?.cover_url && !coverFailed ? (
            <img
              alt=""
              src={data.cover_url}
              onError={() => setCoverFailed(true)}
            />
          ) : (
            <span aria-hidden="true">
              {(heading || "?").trim().charAt(0).toUpperCase()}
            </span>
          )}
        </div>
        <div className="rj-hero-body">
          <h2 dir="auto">{heading}</h2>
          {sub && <div className="rj-row-sub" dir="auto">{sub}</div>}
        </div>
      </section>

      {phase === "loading" && <SkeletonGrid />}

      {phase === "ready" && (
        <div className="grid">
          {tracks.map((track, i) => (
            <RjTile
              key={track.track_key}
              track={track}
              index={i}
              onPlay={() => onOpenSong(tracks, i)}
              onMore={() => onMore(tracks, i)}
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
          <button className="btn" type="button" onClick={() => void load()}>
            {phase === "error" ? COPY.rjRetry : COPY.rjRefresh}
          </button>
        </div>
      )}
    </>
  );
}

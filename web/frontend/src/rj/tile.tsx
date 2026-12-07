import type { CSSProperties } from "react";
import type { Track } from "../api/types";
import { Cover } from "../components/cover";

/** Six skeleton tiles — every catalog grid's loading state (R12). */
export function SkeletonGrid() {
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

/** The tile's accessible name — pure so vitest can pin it. */
export function tileLabel(track: Track): string {
  return "Play " + track.title + (track.artist ? " by " + track.artist : "");
}

/** One catalog song tile. Shared by the feed grid and search results so the
 * cover fallback, duration badge, and a11y contract stay identical. */
export function RjTile({
  track,
  index,
  onPlay,
}: {
  track: Track;
  index: number;
  onPlay: () => void;
}) {
  return (
    <div
      className="tile"
      style={{ "--i": Math.min(index, 12) } as CSSProperties}
      role="button"
      tabIndex={0}
      aria-label={tileLabel(track)}
      onClick={onPlay}
      onKeyDown={(e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        onPlay();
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
  );
}

import type { CSSProperties } from "react";
import type { Track } from "../api/types";
import { Cover } from "../components/cover";
import { COPY } from "../copy";
import { activeInitData } from "../theme";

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

/** The details key's accessible name — distinct from the play name (R9). */
export function tileMoreLabel(track: Track): string {
  return COPY.rjMoreAbout(track.title, track.artist);
}

/** One catalog song tile. Shared by the feed grid and search results so the
 * cover fallback, duration badge, and a11y contract stay identical.
 *
 * The wrapper is not interactive: two sibling native buttons carry the
 * actions. Play starts the visible list as the queue (R8); without initData
 * the stream is unauthenticated, so Play hands over to the sheet instead.
 * The corner key opens the sheet (R9). */
export function RjTile({
  track,
  index,
  onPlay,
  onMore,
}: {
  track: Track;
  index: number;
  onPlay: () => void;
  onMore: () => void;
}) {
  return (
    <div
      className="tile"
      style={{ "--i": Math.min(index, 12) } as CSSProperties}
    >
      <button
        className="rj-tile-play"
        type="button"
        aria-label={tileLabel(track)}
        onClick={() => {
          if (!activeInitData()) {
            onMore();
            return;
          }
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
      </button>
      <button
        className="rj-tile-more"
        type="button"
        aria-label={tileMoreLabel(track)}
        onClick={onMore}
      >
        <span aria-hidden="true">{"\u22ef"}</span>
      </button>
    </div>
  );
}

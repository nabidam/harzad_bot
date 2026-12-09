import { useEffect, useRef, useState } from "react";
import { coverSrc } from "../api/client";
import type { Track } from "../api/types";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { canSaveRj, rjSongId, useRjSave } from "../rj/use-rj-save";

export interface PlayerBarProps {
  track: Track | null;
  mode: "stream" | "preview" | null;
  playing: boolean;
  onToggle: () => void;
  onOpen: () => void;
  onToast: (msg: string) => void;
}

/** v1 playerbar, extended (v2 §5.2): the sub line tells stream vs
 * 30s preview apart; the body opens the Now Playing sheet. 002 U6 adds the
 * catalog add-to-My-music key (R10) — present for catalog RadioJavan rows
 * only, absent for library rows and previews. */
export function PlayerBar({
  track,
  mode,
  playing,
  onToggle,
  onOpen,
  onToast,
}: PlayerBarProps) {
  const [imgFailed, setImgFailed] = useState(false);
  const src = track ? coverSrc(track) : null;
  const songId = rjSongId(track);
  const save = useRjSave(songId);
  // Only the surface that started a save reports it: with the sheet and the
  // bar both mounted, a probe-only "saved" must stay silent.
  const startedFor = useRef<string | null>(null);
  // The last message actually toasted; keyed by the message so a failure
  // toast can never swallow the later success toast (or a retry).
  const toastedMsg = useRef<string | null>(null);

  useEffect(() => {
    setImgFailed(false);
  }, [track]);

  useEffect(() => {
    startedFor.current = null;
    toastedMsg.current = null;
  }, [songId]);

  useEffect(() => {
    if (!songId || startedFor.current !== songId) return;
    if (save.state === "idle") return;
    if (save.state === "saving" && !save.error) return; // spinner only
    const msg =
      save.state === "saved"
        ? COPY.rjSavedToast
        : save.error || COPY.rjSaveError;
    if (toastedMsg.current === msg) return;
    toastedMsg.current = msg;
    onToast(msg);
  }, [save.state, save.error, songId, onToast]);

  const sub = track
    ? mode === "preview"
      ? COPY.previewBtn
      : COPY.playerFullTrack
    : "";
  return (
    <div className="playerbar" id="playerbar" hidden={!track}>
      <div
        className="pb-main"
        role="button"
        tabIndex={0}
        aria-label="Open now playing"
        onClick={onOpen}
        onKeyDown={(e) => {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            onOpen();
          }
        }}
      >
        <div className="pb-cover" id="pb-cover">
          {src && !imgFailed ? (
            <img alt="" src={src} onError={() => setImgFailed(true)} />
          ) : (
            <Icon name="music" />
          )}
        </div>
        <div className="pb-body">
          <div className="pb-title" id="player-title">{track ? track.title : ""}</div>
          <div className="pb-sub" id="player-mode">{sub}</div>
        </div>
      </div>
      {track && canSaveRj(track) && (
        <button
          className="rj-pb-add"
          id="player-add"
          type="button"
          aria-label={COPY.rjAddToMyMusic}
          aria-pressed={save.state === "saved"}
          disabled={save.state === "saving" || save.state === "saved"}
          onClick={() => {
            startedFor.current = songId;
            save.save();
          }}
        >
          <Icon
            name={save.state === "saved" ? "circle-check" : "plus"}
            className={save.state === "saving" ? "spin" : undefined}
          />
        </button>
      )}
      <button
        className="pb-btn"
        id="player-toggle"
        aria-label={playing ? "Pause" : "Play"}
        onClick={onToggle}
      >
        <Icon name={playing ? "player-pause" : "player-play"} />
      </button>
    </div>
  );
}

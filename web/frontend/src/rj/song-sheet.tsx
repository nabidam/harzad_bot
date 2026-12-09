// The RadioJavan song sheet (cycle 001 U3, KJ5).
//
// Cover, title/artist, duration, source badge, primary Play and secondary
// Save to My music. Save runs through the shared `useRjSave` hook (002 U6)
// so the sheet key and the player add key share one save state machine;
// the sheet keeps its own detail fetch for the lyric and the honest error.
import { useEffect, useRef, useState } from "react";
import { api, withInit } from "../api/client";
import type { RjSongDetail, Track } from "../api/types";
import { Cover } from "../components/cover";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { rjSongId, useRjSave } from "./use-rj-save";

export function SongSheet({
  track,
  onClose,
  onPlay,
  onToast,
}: {
  track: Track;
  onClose: () => void;
  onPlay: () => void;
  onToast: (message: string) => void;
}) {
  const xRef = useRef<HTMLButtonElement>(null);
  const [shown, setShown] = useState(false);
  const [detail, setDetail] = useState<RjSongDetail | null>(null);
  const [error, setError] = useState("");

  const songId = rjSongId(track);
  const save = useRjSave(songId, { initialSaved: detail?.saved });
  const startedFor = useRef<string | null>(null);
  const toastedFor = useRef<string | null>(null);

  // The sheet contract (.sheet is translateY(105%) until .open) needs a
  // second frame, exactly like NowPlaying.
  useEffect(() => {
    const id = requestAnimationFrame(() => setShown(true));
    return () => cancelAnimationFrame(id);
  }, []);
  useEffect(() => {
    xRef.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    let alive = true;
    setDetail(null);
    setError("");
    if (!songId) {
      setError(COPY.rjDetailError);
      return;
    }
    api<RjSongDetail>(withInit("/api/rj/song/" + encodeURIComponent(songId)))
      .then((data) => {
        if (alive) setDetail(data);
      })
      .catch(() => {
        if (alive) setError(COPY.rjDetailError);
      });
    return () => {
      alive = false;
    };
  }, [songId]);

  // Only a save this sheet started raises the toast; a probe that found the
  // row already saved stays silent.
  useEffect(() => {
    if (!songId || save.state !== "saved") return;
    if (startedFor.current !== songId || toastedFor.current === songId) return;
    toastedFor.current = songId;
    onToast(COPY.rjSavedToast);
  }, [save.state, songId, onToast]);

  const saveLabel =
    save.state === "saved"
      ? COPY.rjSaved
      : save.state === "saving"
        ? COPY.rjSaving
        : COPY.rjSave;
  const shownError = error || save.error;

  return (
    <>
      <div
        className={"sheet-backdrop" + (shown ? " open" : "")}
        onClick={onClose}
      />
      <div
        className={"sheet rj-sheet" + (shown ? " open" : "")}
        role="dialog"
        aria-modal="true"
        aria-labelledby="rj-sheet-title"
      >
        <div className="grab" aria-hidden="true" />
        <button
          className="sheet-x"
          aria-label={COPY.rjClose}
          onClick={onClose}
          ref={xRef}
        >
          <Icon name="x" />
        </button>

        <div className="sheet-head">
          <div className="sheet-cover">
            <Cover track={track} sheet />
          </div>
          <div className="twrap">
            <h3 id="rj-sheet-title" dir="auto">{track.title}</h3>
            <div dir="auto">{track.artist}</div>
            <div className="rj-sheet-src">
              <span className="rj-badge">{COPY.rjSource}</span>
              {track.duration ? (
                <span className="num">{track.duration}</span>
              ) : null}
            </div>
          </div>
        </div>

        {shownError && (
          <div className="form-err" role="alert">
            <Icon name="alert-circle" />
            <span>{shownError}</span>
          </div>
        )}

        <div className="rj-sheet-actions">
          <button className="btn primary" type="button" onClick={onPlay}>
            <Icon name="player-play" />{" " + COPY.rjPlay}
          </button>
          <button
            className="btn ghost"
            type="button"
            onClick={() => {
              startedFor.current = songId;
              save.save();
            }}
            disabled={
              save.state === "saving" || save.state === "saved" || !detail
            }
            aria-pressed={save.state === "saved"}
          >
            <Icon
              name={save.state === "saved" ? "circle-check" : "download"}
              className={save.state === "saving" ? "spin" : undefined}
            />
            {" " + saveLabel}
          </button>
        </div>

        {detail?.lyric && (
          <details className="rj-lyric">
            <summary>{COPY.rjLyrics}</summary>
            <p dir="auto">{detail.lyric}</p>
          </details>
        )}
      </div>
    </>
  );
}

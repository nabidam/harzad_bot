// The RadioJavan song sheet (cycle 001 U3, KJ5).
//
// Cover, title/artist, duration, source badge, primary Play and secondary
// Save to My music. Save posts to /api/rj/save and polls the job until it
// reaches done/error; the button is disabled while the job runs and reads
// "Saved" once the detail reports saved:true.
import { useEffect, useRef, useState } from "react";
import { ApiError, api, withInit } from "../api/client";
import type { RjSaveJob, RjSongDetail, Track } from "../api/types";
import { Cover } from "../components/cover";
import { COPY } from "../copy";
import { Icon } from "../icons";
import { activeInitData } from "../theme";

type SaveState = "idle" | "saving" | "saved";

const POLL_MS = 700;
const POLL_TRIES = 260; // ~3 minutes; the server prunes jobs after an hour

function sleep(ms: number) {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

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
  const mounted = useRef(true);
  const [shown, setShown] = useState(false);
  const [detail, setDetail] = useState<RjSongDetail | null>(null);
  const [save, setSave] = useState<SaveState>("idle");
  const [error, setError] = useState("");

  const songId = track.track_key.startsWith("rj:")
    ? track.track_key.slice(3)
    : track.track_key;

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
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  useEffect(() => {
    let alive = true;
    setDetail(null);
    setError("");
    setSave("idle");
    api<RjSongDetail>(withInit("/api/rj/song/" + encodeURIComponent(songId)))
      .then((data) => {
        if (!alive) return;
        setDetail(data);
        setSave(data.saved ? "saved" : "idle");
      })
      .catch(() => {
        if (alive) setError(COPY.rjDetailError);
      });
    return () => {
      alive = false;
    };
  }, [songId]);

  const runSave = async () => {
    if (save !== "idle") return;
    if (!activeInitData()) {
      setError(COPY.rjSaveNeedsTelegram);
      return;
    }
    setSave("saving");
    setError("");
    try {
      const { job_id } = await api<{ job_id: string }>("/api/rj/save", {
        id: songId,
      });
      for (let i = 0; i < POLL_TRIES; i++) {
        const job = await api<RjSaveJob>(
          withInit("/api/rj/save/" + encodeURIComponent(job_id)),
        );
        if (!mounted.current) return;
        if (job.state === "done") {
          setSave("saved");
          onToast(COPY.rjSavedToast);
          return;
        }
        if (job.state === "error") {
          setSave("idle");
          setError(job.error || COPY.rjSaveError);
          return;
        }
        await sleep(POLL_MS);
      }
      setSave("idle");
      setError(COPY.rjSaveError);
    } catch (err) {
      if (!mounted.current) return;
      setSave("idle");
      if (err instanceof ApiError && err.status === 401) {
        setError(COPY.rjSaveNeedsTelegram);
      } else if (err instanceof ApiError && err.message) {
        setError(err.message);
      } else {
        setError(COPY.rjSaveError);
      }
    }
  };

  const saveLabel =
    save === "saved" ? COPY.rjSaved : save === "saving" ? COPY.rjSaving : COPY.rjSave;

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

        {error && (
          <div className="form-err" role="alert">
            <Icon name="alert-circle" />
            <span>{error}</span>
          </div>
        )}

        <div className="rj-sheet-actions">
          <button className="btn primary" type="button" onClick={onPlay}>
            <Icon name="player-play" />{" " + COPY.rjPlay}
          </button>
          <button
            className="btn ghost"
            type="button"
            onClick={() => void runSave()}
            disabled={save !== "idle" || !detail}
            aria-pressed={save === "saved"}
          >
            <Icon
              name={save === "saved" ? "circle-check" : "download"}
              className={save === "saving" ? "spin" : undefined}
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

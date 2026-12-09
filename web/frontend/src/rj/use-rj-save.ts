// 002 U6 — the one RadioJavan save state machine (R10).
//
// The player bar's add key and the song sheet's Save key both run through
// this hook, so probe / 409 / 401 / poll semantics can never drift between
// the two surfaces. The hook owns the whole job lifecycle:
//
//   probe /api/rj/song/<id>  -> saved | idle
//   POST /api/rj/save        -> 202 job_id (409 = one active save already)
//   poll /api/rj/save/<job>  -> done = saved, error = the job's own sentence
//
// Every async step carries a generation number; changing the song id or
// unmounting bumps it, so a late probe, POST reply or poll from the old
// track is dropped instead of overwriting the new surface.
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, api, withInit } from "../api/client";
import type { RjSaveJob, RjSongDetail, Track } from "../api/types";
import { COPY } from "../copy";
import { activeInitData } from "../theme";

export type RjSaveState = "idle" | "saving" | "saved" | "error";

const POLL_MS = 700;
const POLL_TRIES = 260; // ~3 minutes; the server prunes jobs after an hour
// A 409 means someone else's save owns the job; we cannot poll it, so we
// watch the song instead: slow probes until it lands (or ~2 minutes pass
// and the key opens again so a retry is possible).
const REPROBE_MS = 3000;
const REPROBE_TRIES = 40;

function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => window.setTimeout(resolve, ms));
}

/** The catalog song id a track stands for: only a `catalog` RadioJavan row
 * with an `rj:<id>` key. A saved RJ row is a `library` row (it streams the
 * Telegram copy), and previews / other providers are not catalog songs. */
export function rjSongId(track: Track | null): string | null {
  if (!track || track.origin !== "catalog" || track.source !== "radiojavan") {
    return null;
  }
  if (!track.track_key.startsWith("rj:")) return null;
  const id = track.track_key.slice(3);
  return id || null;
}

/** True only while a catalog RadioJavan track plays (R10). */
export function canSaveRj(track: Track | null): boolean {
  return rjSongId(track) !== null;
}

export function useRjSave(
  songId: string | null,
  opts?: { initialSaved?: boolean },
): { state: RjSaveState; error: string; save: () => void } {
  const initialSaved = !!opts?.initialSaved;
  const [state, setState] = useState<RjSaveState>(
    initialSaved && songId ? "saved" : "idle",
  );
  const [error, setError] = useState("");
  const stateRef = useRef(state);
  stateRef.current = state;
  // The seed is read when the id changes (first paint included); a late
  // seed from the sheet's detail fetch must never clobber a running job.
  const seedRef = useRef(initialSaved);
  seedRef.current = initialSaved;
  // Bumped on id change and on unmount; stale async work compares against it.
  const gen = useRef(0);
  // A save owns the lifecycle from the tap on: a probe still in flight for
  // the same song must not answer "not saved yet" over a running job.
  const jobStarted = useRef(false);

  useEffect(() => {
    const mine = ++gen.current;
    jobStarted.current = false;
    setState(seedRef.current && songId ? "saved" : "idle");
    setError("");
    if (!songId || !activeInitData()) return;
    api<RjSongDetail>(withInit("/api/rj/song/" + encodeURIComponent(songId)))
      .then((data) => {
        if (mine !== gen.current || jobStarted.current) return;
        setState(data.saved ? "saved" : "idle");
      })
      .catch((err: unknown) => {
        if (mine !== gen.current) return;
        setState("error");
        setError(
          err instanceof ApiError && err.status === 401
            ? COPY.rjSaveNeedsTelegram
            : COPY.rjSaveError,
        );
      });
    return () => {
      if (gen.current === mine) gen.current++;
    };
  }, [songId]);

  const save = useCallback(() => {
    if (!songId) return;
    const now = stateRef.current;
    if (now === "saving" || now === "saved") return;
    if (!activeInitData()) {
      setState("error");
      setError(COPY.rjSaveNeedsTelegram);
      return;
    }
    const mine = gen.current;
    jobStarted.current = true;
    setState("saving");
    setError("");
    void (async () => {
      try {
        const { job_id } = await api<{ job_id: string }>("/api/rj/save", {
          id: songId,
        });
        if (mine !== gen.current) return;
        for (let i = 0; i < POLL_TRIES; i++) {
          await sleep(POLL_MS);
          if (mine !== gen.current) return;
          const job = await api<RjSaveJob>(
            withInit("/api/rj/save/" + encodeURIComponent(job_id)),
          );
          if (mine !== gen.current) return;
          if (job.state === "done") {
            setState("saved");
            return;
          }
          if (job.state === "error") {
            setState("error");
            setError(job.error || COPY.rjSaveError);
            return;
          }
        }
        setState("error");
        setError(COPY.rjSaveError);
      } catch (err) {
        if (mine !== gen.current) return;
        if (err instanceof ApiError && err.status === 409) {
          // One active save per user; that job is not ours to poll, so the
          // key waits on the song instead of starting a second download.
          // Otherwise it would stay disabled with no way to see the result.
          setState("saving");
          setError(COPY.rjAlreadySaving);
          for (let i = 0; i < REPROBE_TRIES; i++) {
            await sleep(REPROBE_MS);
            if (mine !== gen.current) return;
            try {
              const detail = await api<RjSongDetail>(
                withInit("/api/rj/song/" + encodeURIComponent(songId)),
              );
              if (mine !== gen.current) return;
              if (detail.saved) {
                setState("saved");
                setError("");
                return;
              }
            } catch {
              // the other save is still running: keep watching
            }
          }
          // Gave up watching: open the key again (the copy stays as the
          // honest explanation) so a retry is one tap away.
          setState("idle");
          return;
        }
        setState("error");
        if (err instanceof ApiError && err.status === 401) {
          setError(COPY.rjSaveNeedsTelegram);
        } else if (err instanceof ApiError && err.message) {
          setError(err.message);
        } else {
          setError(COPY.rjSaveError);
        }
      }
    })();
  }, [songId]);

  return { state, error, save };
}

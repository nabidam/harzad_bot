import { useCallback, useEffect, useRef, useState } from "react";
import { api, jobAlive } from "../api/client";
import type { Job, User } from "../api/types";
import { COPY, STATE_LABEL, fmtElapsed } from "../copy";
import {
  buildProbeOptions,
  effectiveMode,
  isYoutubeUrl,
  loadHeight,
  loadMode,
  pickHeight,
  saveHeight,
  saveMode,
  type DlMode,
  type ProbeResult,
} from "../download-options";
import { Icon } from "../icons";
import { haptic, inTG, tgDownloadFile, tgOpenTelegramLink } from "../theme";

/** "29:52" or "1:03:12" — the probe panel's duration tail. */
function fmtDur(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  const mm = h > 0 ? String(m) : String(m).padStart(2, "0");
  return (h > 0 ? h + ":" : "") + mm + ":" + String(r).padStart(2, "0");
}

export interface DownloadTabProps {
  user: User | null;
  authed: boolean;
  toast: (msg: string) => void;
}

export function DownloadTab({ user, authed, toast }: DownloadTabProps) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [taskLabel, setTaskLabel] = useState(STATE_LABEL.starting);
  const [elapsed, setElapsed] = useState(0);
  const [formError, setFormError] = useState<string | null>(null);
  const [result, setResult] = useState<Job | null>(null);
  // Per-video options (v2 §4.3 extension): the probe for the typed URL,
  // the user's mode/height/subtitles selection (remembered per browser),
  // and the honest "probe failed — defaults apply" note.
  const [probe, setProbe] = useState<ProbeResult | null>(null);
  const [probing, setProbing] = useState(false);
  const [probeFailed, setProbeFailed] = useState(false);
  const [mode, setMode] = useState<DlMode>(() => loadMode());
  const [selHeight, setSelHeight] = useState<number | null>(null);
  const [subs, setSubs] = useState(false);
  const [activeLabel, setActiveLabel] = useState<string | null>(null);
  const [cancelling, setCancelling] = useState(false);
  const probeSeq = useRef(0);
  const pollTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const jobIdRef = useRef<string | null>(null);

  // v1 startElapsed: 1s tick, visible after 5s.
  useEffect(() => {
    if (!busy) return;
    const startAt = Date.now();
    setElapsed(0);
    const t = window.setInterval(() => {
      const s = Math.floor((Date.now() - startAt) / 1000);
      if (s >= 5) setElapsed(s);
    }, 1000);
    return () => window.clearInterval(t);
  }, [busy]);

  useEffect(
    () => () => {
      if (pollTimer.current) window.clearTimeout(pollTimer.current);
    },
    [],
  );

  // The probe: a YouTube URL (debounced 700ms after the last keystroke)
  // gets its real option set — heights, audio, subtitles — before the
  // download is committed. Non-YouTube URLs skip it entirely (v1 flow).
  // A failed probe degrades to the v1 default download, never blocks it.
  useEffect(() => {
    setProbe(null);
    setProbeFailed(false);
    setSelHeight(null);
    setSubs(false);
    const u = url.trim();
    if (!isYoutubeUrl(u) || u.length < 12) {
      setProbing(false);
      return;
    }
    setProbing(true);
    const seq = ++probeSeq.current;
    const t = window.setTimeout(async () => {
      try {
        // A hung probe must never hold the download hostage: 12s cap,
        // then it degrades to the default-quality download path.
        const p = await Promise.race([
          api<ProbeResult>("/api/jobs/probe", { url: u }),
          new Promise<never>((_, rej) =>
            window.setTimeout(() => rej(new Error("probe timed out")), 12000),
          ),
        ]);
        if (probeSeq.current !== seq) return; // a newer URL won the race
        setProbe(p);
        setSelHeight(pickHeight(p, loadHeight()));
      } catch {
        if (probeSeq.current !== seq) return;
        setProbeFailed(true);
      } finally {
        if (probeSeq.current === seq) setProbing(false);
      }
    }, 700);
    return () => window.clearTimeout(t);
  }, [url]);

  const poll = useCallback(async (id: string) => {
    let job: Job;
    try {
      job = await api<Job>("/api/jobs/" + id);
    } catch {
      return; // pruned job — v1: silent, taskcard keeps its last state
    }
    if (job.state === "done") {
      setBusy(false);
      haptic("success");
      setResult(job);
    } else if (job.state === "error") {
      setBusy(false);
      setFormError(job.error || COPY.failed);
      haptic("error");
    } else if (job.state === "cancelled") {
      setBusy(false);
      setCancelling(false);
      setActiveLabel(null);
      haptic("light");
      toast(COPY.downloadCancelled);
    } else {
      setTaskLabel(STATE_LABEL[job.state] || job.state);
      pollTimer.current = setTimeout(() => poll(id), 2000);
    }
  }, [toast]);

  // The selection actually sent: the probed video's real capabilities
  // decide; without a probe (non-YouTube, probe pending or failed) it is
  // nothing — the server's v1 default (720p mp4) applies.
  const effMode: DlMode | null = probe
    ? effectiveMode(probe, mode)
    : null;
  const effHeight: number | null =
    probe && effMode === "video"
      ? selHeight !== null && probe.video_heights.includes(selHeight)
        ? selHeight
        : pickHeight(probe, loadHeight())
      : null;
  const optsTo = useCallback(
    (u: string) =>
      probe && effMode && effHeight !== null
        ? buildProbeOptions(u, { mode: effMode, height: effHeight, subtitles: subs })
        : undefined,
    [probe, effMode, effHeight, subs],
  );

  const startDownload = useCallback(async () => {
    const u = url.trim();
    if (!u || busy) return;
    // A pending probe must not land its state on top of a running task.
    probeSeq.current++;
    setProbing(false);
    setFormError(null);
    setResult(null);
    setBusy(true);
    setCancelling(false);
    setTaskLabel(STATE_LABEL.starting);
    const opts = optsTo(u);
    setActiveLabel(opts ? labelFor(opts.mode, opts.height) : null);
    try {
      const job = await api<Job>("/api/jobs", opts ? { url: u, options: opts } : { url: u });
      jobIdRef.current = job.id;
      poll(job.id);
    } catch (e) {
      setBusy(false);
      setFormError(e instanceof Error ? e.message : String(e));
      haptic("error");
    }
  }, [url, optsTo, poll, busy]);

  // Cancel asks the server to abort at the next yt-dlp progress hook. The
  // task card keeps the last state until the poll sees "cancelled", so the
  // button says "Cancelling…" rather than pretending it already stopped.
  const cancelDownload = useCallback(async () => {
    const id = jobIdRef.current;
    if (!id || cancelling) return;
    setCancelling(true);
    haptic("light");
    try {
      await api("/api/jobs/" + id + "/cancel");
    } catch (e) {
      setCancelling(false);
      toast(e instanceof Error ? e.message : String(e));
    }
  }, [cancelling, toast]);

  const saveFile = useCallback(async () => {
    const job = result;
    if (!job) return;
    if (!(await jobAlive(job.id))) {
      setFormError(COPY.expired);
      haptic("error");
      return;
    }
    haptic("light");
    if (inTG && job.file_url) {
      const handed = tgDownloadFile(
        job.file_url,
        job.file_name || COPY.saveFallbackName,
        (accepted) => {
          if (!accepted) toast(COPY.downloadCancelled);
        },
      );
      if (!handed) window.open(job.file_url, "_blank");
    } else if (job.file_url) {
      window.open(job.file_url, "_blank");
    }
  }, [result, toast]);

  const openLink = useCallback(async (e: React.MouseEvent) => {
    e.preventDefault();
    const job = result;
    if (!job) return;
    if (!(await jobAlive(job.id))) {
      setFormError(COPY.expired);
      haptic("error");
      return;
    }
    if (job.file_url) window.open(job.file_url, "_blank");
  }, [result]);

  const openChat = useCallback(() => {
    haptic("light");
    if (!tgOpenTelegramLink(COPY.botLink)) window.open(COPY.botLink, "_blank");
  }, []);

  const isYt = isYoutubeUrl(url.trim());

  return (
    <>
      <div className="hero">
        <h1 id="greet">{user ? "Hi, " + (user.first_name || "") : COPY.greet}</h1>
        <p>{COPY.hero}</p>
      </div>

      <a className="rj-entry" id="rj-entry" href="/radiojavan">
        <span className="rj-entry-art" aria-hidden="true">
          <Icon name="music" />
        </span>
        <span className="rj-entry-body">
          <span className="rj-entry-title">{COPY.rjTitle}</span>
          <span className="rj-entry-desc">{COPY.rjEntryDesc}</span>
        </span>
        <Icon name="chevron-right" className="rj-row-go" />
      </a>

      {result && (
        <div className="card" id="result">
          <div className="result-head">
            <span className="task-ico ok" id="result-ico">
              <Icon name="circle-check" />
            </span>
            <div className="task-body">
              <div className="task-label" id="result-title">
                {result.title || COPY.resultFallbackTitle}
              </div>
              <div className="task-label result-meta num" id="result-meta">
                {[result.file_name, result.file_size_mb ? result.file_size_mb + " MB" : null]
                  .filter(Boolean)
                  .join("  ·  ")}
              </div>
            </div>
          </div>
          <button className="btn primary" id="save-btn" onClick={saveFile}>
            <Icon name="cloud-download" />{" " + COPY.saveToDevice}
          </button>
          <div className="row2">
            {result.file_url && (
              <a
                className="btn ghost"
                id="open-link"
                href={result.file_url}
                target="_blank"
                rel="noopener"
                onClick={openLink}
              >
                <Icon name="link" />{" " + COPY.downloadViaLink}
              </a>
            )}
            <button className="btn ghost" id="open-chat" onClick={openChat}>
              <Icon name="message" />{" " + COPY.openInChat}
            </button>
          </div>
          <div className="hint" id="result-hint">
            {result.file_id ? COPY.resultChatHint : COPY.resultAppHint}
          </div>
        </div>
      )}

      {busy && (
        <div className="card" id="taskcard">
          <div className="task-row">
            <span className="task-ico" id="task-ico">
              <Icon name="loader-2" className="spin" />
            </span>
            <div className="task-body">
              <div className="task-label" id="task-label">
                {taskLabel}
                {activeLabel && (
                  <span className="task-target" id="task-target">
                    {activeLabel}
                  </span>
                )}
              </div>
              {elapsed >= 5 && (
                <div className="task-elapsed num" id="task-elapsed">
                  <span id="task-elapsed-ico">
                    <Icon name="clock" />
                  </span>
                  <span id="task-sec">{fmtElapsed(elapsed)}</span>&nbsp;elapsed
                </div>
              )}
            </div>
          </div>
          <div className="bar" aria-hidden="true"><span className="bar-fill"></span></div>
          <button
            className="btn ghost danger"
            id="cancel-btn"
            style={{ marginTop: 10 }}
            onClick={cancelDownload}
            disabled={cancelling}
          >
            {cancelling ? COPY.cancelling : COPY.cancelDownload}
          </button>
        </div>
      )}

      <div className="card">
        <div className="urlrow">
          <span id="url-ico">
            <Icon name="link" />
          </span>
          <input
            type="text"
            id="url"
            placeholder={COPY.urlPlaceholder}
            inputMode="url"
            autoComplete="off"
            autoCapitalize="off"
            spellCheck={false}
            value={url}
            disabled={busy}
            onChange={(e) => {
              setUrl(e.target.value);
              // a stale failure belongs to the URL that caused it
              if (formError) setFormError(null);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") startDownload();
            }}
          />
        </div>
        <div className="platforms">YouTube &middot; Instagram &middot; Pinterest &middot; TikTok &middot; Spotify</div>
        {isYt && probing && !busy && (
          <div className="hint" id="dl-probing" aria-live="polite">
            {COPY.dlFetching}
          </div>
        )}
        {probe && (
          <div className="dl-opts" id="dl-opts">
            <div className="dl-opts-title" id="dl-opts-title">
              <span className="dl-opts-ttext">
                {probe.title || ""}
                {probe.duration ? "  ·  " + fmtDur(probe.duration) : ""}
              </span>
            </div>
            <div className="seg" role="group" aria-label={COPY.dlType}>
              {(["video", "audio"] as DlMode[]).map((m) => {
                const offered =
                  m === "video" ? probe.video_heights.length > 0 : probe.audio;
                return (
                  <button
                    key={m}
                    type="button"
                    className={effMode === m ? "active" : ""}
                    data-mode={m}
                    aria-pressed={effMode === m}
                    disabled={busy || !offered}
                    onClick={() => {
                      if (m === effMode) return;
                      setMode(m);
                      saveMode(m);
                      haptic("light");
                    }}
                  >
                    {m === "video" ? COPY.dlVideo : COPY.dlAudio}
                  </button>
                );
              })}
            </div>
            {effMode === "video" && probe.video_heights.length > 0 && (
              <div className="chips" id="height-chips" role="group" aria-label={COPY.dlHeights}>
                {probe.video_heights.map((h) => (
                  <button
                    key={h}
                    type="button"
                    className={"chip" + (effHeight === h ? " active" : "")}
                    data-height={h}
                    aria-pressed={effHeight === h}
                    disabled={busy}
                    onClick={() => {
                      setSelHeight(h);
                      saveHeight(h);
                      haptic("light");
                    }}
                  >
                    {h}p
                  </button>
                ))}
              </div>
            )}
            {effMode === "video" && probe.subtitles.length > 0 && (
              <div className="chips" id="subs-chips" role="group" aria-label={COPY.dlSubtitles}>
                <button
                  type="button"
                  className={"chip" + (subs ? " active" : "")}
                  id="subs-chip"
                  aria-pressed={subs}
                  disabled={busy}
                  onClick={() => {
                    setSubs(!subs);
                    haptic("light");
                  }}
                >
                  {COPY.dlSubtitles}
                </button>
              </div>
            )}
          </div>
        )}
        {isYt && probeFailed && (
          <div className="hint" id="dl-probe-fail">
            {COPY.probeFailedHint}
          </div>
        )}
        {!busy && (
          <button className="btn primary" id="dl-btn" onClick={startDownload}>Download</button>
        )}
        {formError && (
          <div className="form-err" id="dl-err" role="alert">
            <span id="dl-err-ico">
              <Icon name="alert-circle" />
            </span>
            <span id="dl-err-text">{formError}</span>
          </div>
        )}
        <div className="hint" id="mode-hint" hidden={authed ? !!user : true}>
          {COPY.modeHint}
        </div>
      </div>
    </>
  );
}

/** The short label the taskcard shows next to the state ("1080p",
 * "Audio"). */
function labelFor(mode: DlMode, height: number | undefined): string {
  if (mode === "audio") return "Audio";
  const h = height ? height + "p" : "720p";
  return h;
}

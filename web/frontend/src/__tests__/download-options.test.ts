// Download-options mapping (v2 spec §8): which URLs get the option row,
// how a chip selection becomes the `options` body, and the localStorage
// round-trip. download-options.ts is pure — node environment.
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import {
  HEIGHT_LS_KEY,
  LS_KEY,
  MODE_LS_KEY,
  TARGETS,
  DEFAULT_TARGET,
  buildOptions,
  buildProbeOptions,
  defaultSelection,
  effectiveMode,
  isYoutubeUrl,
  loadHeight,
  loadMode,
  loadTarget,
  pickHeight,
  saveHeight,
  saveMode,
  saveTarget,
} from "../download-options";

describe("isYoutubeUrl", () => {
  it("accepts every server-authorized host", () => {
    for (const u of [
      "https://youtube.com/watch?v=abc",
      "https://www.youtube.com/watch?v=abc",
      "https://m.youtube.com/watch?v=abc",
      "https://music.youtube.com/watch?v=abc",
      "https://youtu.be/abc",
    ]) {
      expect(isYoutubeUrl(u), u).toBe(true);
    }
  });

  it("is case-insensitive on the host", () => {
    expect(isYoutubeUrl("https://WWW.YouTube.com/watch?v=x")).toBe(true);
  });

  it("rejects lookalikes and other providers", () => {
    for (const u of [
      "https://notyoutube.com/watch?v=x",
      "https://youtube.com.evil.io/x",
      "https://soundcloud.com/x",
      "https://vimeo.com/123",
      "",
      "not a url",
    ]) {
      expect(isYoutubeUrl(u), u).toBe(false);
    }
  });
});

describe("buildOptions", () => {
  const YT = "https://youtube.com/watch?v=abc";

  it("sends {target} for a valid YouTube selection", () => {
    expect(buildOptions(YT, "video_1080")).toEqual({ target: "video_1080" });
    expect(buildOptions("https://youtu.be/abc", "audio_best")).toEqual({
      target: "audio_best",
    });
    // "default" is a real server target (the v1 behavior), sent explicitly
    expect(buildOptions(YT, "default")).toEqual({ target: "default" });
  });

  it("sends nothing for non-YouTube URLs (the server would 400)", () => {
    expect(buildOptions("https://soundcloud.com/x", "video_1080")).toBe(
      undefined,
    );
  });

  it("sends nothing for a target the client does not recognize", () => {
    expect(buildOptions(YT, "video_1440")).toBe(undefined);
    expect(buildOptions(YT, "")).toBe(undefined);
    expect(buildOptions(YT, "DEFAULT")).toBe(undefined);
  });
});

describe("localStorage round-trip", () => {
  const store = new Map<string, string>();
  const fakeStorage = {
    getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
    clear: () => void store.clear(),
  };

  beforeEach(() => {
    store.clear();
    (globalThis as Record<string, unknown>).localStorage = fakeStorage;
  });

  afterEach(() => {
    delete (globalThis as Record<string, unknown>).localStorage;
  });

  it("defaults when nothing is stored", () => {
    expect(loadTarget()).toBe(DEFAULT_TARGET);
  });

  it("round-trips a saved target", () => {
    saveTarget("audio_best");
    expect(loadTarget()).toBe("audio_best");
    expect(store.get(LS_KEY)).toBe("audio_best");
  });

  it("rejects a corrupted value and falls back to default", () => {
    store.set(LS_KEY, "video_1440");
    expect(loadTarget()).toBe(DEFAULT_TARGET);
    store.set(LS_KEY, "");
    expect(loadTarget()).toBe(DEFAULT_TARGET);
  });

  it("survives missing localStorage (private mode)", () => {
    delete (globalThis as Record<string, unknown>).localStorage;
    expect(loadTarget()).toBe(DEFAULT_TARGET);
    expect(() => saveTarget("video_360")).not.toThrow();
  });
});

describe("TARGETS", () => {
  it("matches the server's target set exactly (web/app.py / utils/youtube_dl.py)", () => {
    expect([...TARGETS].sort()).toEqual(
      [
        "audio_best",
        "default",
        "video_1080",
        "video_360",
        "video_480",
        "video_720",
      ].sort(),
    );
  });
});

// ---- per-video options (probe-driven, v2 §4.3 extension) ---------------------

describe("pickHeight", () => {
  const probe = { video_heights: [720, 480, 360] };

  it("prefers the remembered height when the video still offers it", () => {
    expect(pickHeight(probe, 480)).toBe(480);
    expect(pickHeight(probe, 720)).toBe(720);
  });

  it("falls back to the highest offered when the remembered one is gone", () => {
    expect(pickHeight(probe, 1080)).toBe(720);
    expect(pickHeight(probe, null)).toBe(720);
  });

  it("keeps the 720 fallback when the video offers no mp4 heights", () => {
    expect(pickHeight({ video_heights: [] }, 1080)).toBe(720);
  });
});

describe("effectiveMode", () => {
  it("keeps the wanted mode when the video offers it", () => {
    expect(
      effectiveMode({ video_heights: [720], audio: true }, "video"),
    ).toBe("video");
    expect(
      effectiveMode({ video_heights: [720], audio: true }, "audio"),
    ).toBe("audio");
  });

  it("forces audio when the video has no mp4 video", () => {
    expect(effectiveMode({ video_heights: [], audio: true }, "video")).toBe(
      "audio",
    );
  });

  it("forces video when the video has no m4a audio", () => {
    expect(effectiveMode({ video_heights: [360], audio: false }, "audio")).toBe(
      "video",
    );
  });
});

describe("buildProbeOptions (per-video)", () => {
  const YT = "https://youtu.be/abc";
  const probe = { video_heights: [1080, 720, 480] };

  it("sends {mode,height,subtitles?} for a video selection", () => {
    expect(
      buildProbeOptions(YT, { mode: "video", height: 1080, subtitles: true }, probe),
    ).toEqual({ mode: "video", height: 1080, subtitles: true });
    // subtitles false is omitted (the server default)
    expect(
      buildProbeOptions(YT, { mode: "video", height: 720, subtitles: false }, probe),
    ).toEqual({ mode: "video", height: 720 });
  });

  it("sends {mode:audio} only for audio", () => {
    expect(
      buildProbeOptions(YT, { mode: "audio", height: 720, subtitles: true }, probe),
    ).toEqual({ mode: "audio" });
  });

  it("drops a height the probe does not offer (server would 400 it)", () => {
    expect(
      buildProbeOptions(YT, { mode: "video", height: 1440, subtitles: false }, probe),
    ).toEqual({ mode: "video" });
    // without a probe the client trusts its own state
    expect(
      buildProbeOptions(YT, { mode: "video", height: 1440, subtitles: false }),
    ).toEqual({ mode: "video", height: 1440 });
  });

  it("sends nothing for non-YouTube URLs", () => {
    expect(
      buildProbeOptions("https://soundcloud.com/x", {
        mode: "video",
        height: 720,
        subtitles: false,
      }),
    ).toBeUndefined();
  });
});

describe("defaultSelection", () => {
  it("is the v1 behavior (720p mp4, no subtitles)", () => {
    expect(defaultSelection()).toEqual({
      mode: "video",
      height: 720,
      subtitles: false,
    });
  });
});

describe("mode/height localStorage round-trip", () => {
  const store = new Map<string, string>();
  const fakeStorage = {
    getItem: (k: string) => (store.has(k) ? store.get(k)! : null),
    setItem: (k: string, v: string) => void store.set(k, v),
    removeItem: (k: string) => void store.delete(k),
    clear: () => void store.clear(),
  };

  beforeEach(() => {
    store.clear();
    (globalThis as Record<string, unknown>).localStorage = fakeStorage;
  });

  afterEach(() => {
    delete (globalThis as Record<string, unknown>).localStorage;
  });

  it("defaults to video and no remembered height", () => {
    expect(loadMode()).toBe("video");
    expect(loadHeight()).toBeNull();
  });

  it("round-trips a saved mode + height", () => {
    saveMode("audio");
    saveHeight(480);
    expect(loadMode()).toBe("audio");
    expect(loadHeight()).toBe(480);
    expect(store.get(MODE_LS_KEY)).toBe("audio");
    expect(store.get(HEIGHT_LS_KEY)).toBe("480");
  });

  it("rejects corrupted values", () => {
    store.set(MODE_LS_KEY, "webm");
    expect(loadMode()).toBe("video");
    store.set(HEIGHT_LS_KEY, "720p");
    expect(loadHeight()).toBeNull();
    store.set(HEIGHT_LS_KEY, "-8");
    expect(loadHeight()).toBeNull();
  });

  it("survives missing localStorage (private mode)", () => {
    delete (globalThis as Record<string, unknown>).localStorage;
    expect(loadMode()).toBe("video");
    expect(loadHeight()).toBeNull();
    expect(() => saveMode("audio")).not.toThrow();
    expect(() => saveHeight(360)).not.toThrow();
  });
});

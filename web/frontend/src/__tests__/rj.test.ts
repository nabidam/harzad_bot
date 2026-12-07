// RadioJavan page mapping + player routing (cycle 001 U1). Pure: no DOM,
// no network.
import { describe, expect, it } from "vitest";
import { coverSrc } from "../api/client";
import type { RjItem } from "../api/types";
import { setTestInitData } from "../theme";
import { streamUrl } from "../use-player";
import { fmtDuration, rjTrack } from "../rj/rj";
import { tileLabel } from "../rj/tile";

const ITEM: RjItem = {
  id: "160886",
  title: "Zakaria",
  artist: "Sasy",
  album: null,
  duration_sec: 266.616,
  cover_url: "https://cdn.example/x.jpg",
  permalink: "Sasy-Zakaria",
  share_url: "https://rj.app/m/4qL5PDbl",
};

describe("fmtDuration", () => {
  it("formats m:ss, floors, and matches the library", () => {
    expect(fmtDuration(266.616)).toBe("4:26");
    expect(fmtDuration(59)).toBe("0:59");
  });

  it("keeps minutes unbounded like duration_fmt", () => {
    expect(fmtDuration(3723)).toBe("62:03");
  });

  it("is null for missing/invalid/zero input", () => {
    expect(fmtDuration(null)).toBeNull();
    expect(fmtDuration(undefined)).toBeNull();
    expect(fmtDuration(NaN)).toBeNull();
    expect(fmtDuration(-1)).toBeNull();
    expect(fmtDuration(0)).toBeNull();
  });
});

describe("rjTrack", () => {
  it("maps an RjItem to a playable, saveable Track", () => {
    const t = rjTrack(ITEM);
    expect(t.track_key).toBe("rj:160886");
    expect(t.title).toBe("Zakaria");
    expect(t.artist).toBe("Sasy");
    expect(t.source).toBe("radiojavan");
    expect(t.origin).toBe("catalog");
    expect(t.has_stream).toBe(true);
    expect(t.has_cover).toBe(true);
    expect(t.duration).toBe("4:26");
    expect(t.duration_sec).toBeCloseTo(266.616);
    // the cover crosses our proxy, never the CDN directly
    expect(t.cover_url).toBe("/api/rj/cover/160886");
  });

  it("falls back to the letter tile without a cover", () => {
    const t = rjTrack({ ...ITEM, cover_url: null });
    expect(t.has_cover).toBe(false);
    expect(t.cover_url).toBeNull();
  });
});

describe("streamUrl routing", () => {
  it("routes RadioJavan rows to /api/rj/stream/<id>", () => {
    setTestInitData(null);
    expect(streamUrl(rjTrack(ITEM))).toBe("/api/rj/stream/160886");
  });

  it("routes a saved RJ row (source radiojavan) to the library proxy", () => {
    setTestInitData(null);
    expect(
      streamUrl({
        track_key: "rj:160886",
        title: "Zakaria",
        artist: "Sasy",
        has_cover: true,
        has_stream: true,
        source: "radiojavan",
        origin: "library",
        request_count: 3,
      }),
    ).toBe("/api/library/track/rj%3A160886/stream");
  });

  it("never replays a saved RJ row through the catalog proxy", () => {
    setTestInitData(null);
    const saved = {
      track_key: "rj:160886",
      title: "Zakaria",
      artist: "Sasy",
      has_cover: true,
      has_stream: false, // cloud copy gone: "Get again" restores it
      source: "radiojavan",
      origin: "library" as const,
      request_count: 3,
    };
    expect(streamUrl(saved)).not.toContain("/api/rj/stream");
  });

  it("keeps library rows on the Telegram file proxy", () => {
    setTestInitData(null);
    expect(
      streamUrl({
        track_key: "spotify:abc",
        title: "T",
        artist: "A",
        has_cover: false,
        has_stream: true,
        source: "spotify",
        request_count: 1,
      }),
    ).toBe("/api/library/track/spotify%3Aabc/stream");
  });
});

describe("tileLabel (R13 accessible name)", () => {
  it("names the tile with title and artist", () => {
    expect(tileLabel(rjTrack(ITEM))).toBe("Play Zakaria by Sasy");
  });

  it("works without an artist", () => {
    expect(tileLabel({ ...rjTrack(ITEM), artist: "" })).toBe("Play Zakaria");
  });
});

describe("coverSrc", () => {
  it("prefers the provider cover_url when present", () => {
    expect(
      coverSrc({ track_key: "rj:1", has_cover: true, cover_url: "/api/rj/cover/1" }),
    ).toBe("/api/rj/cover/1");
  });

  it("falls back to the library cover proxy", () => {
    setTestInitData(null);
    expect(coverSrc({ track_key: "spotify:abc", has_cover: true })).toBe(
      "/api/library/cover/spotify%3Aabc",
    );
  });
});

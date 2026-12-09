// 002 U5 — the tile's two controls (R8/R9) and the page's instant play (R8).
// 002 U6 — the player add key and the shared save hook (R10).
//
// The tile is a non-interactive wrapper around two native buttons, so a
// browser gives Enter/Space to each control for free. jsdom does not
// synthesize a native button's key activation, so `keyActivate` pins the DOM
// guarantee (<button type="button">) and replays the click the browser emits
// for that key; the two handlers must never see each other's activation.
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { PlayerApi } from "../use-player";
import type { RjItem, Track } from "../api/types";
import { setTestInitData } from "../theme";
import { streamUrl } from "../use-player";
import { rjTrack } from "../rj/rj";
import { RjTile, tileLabel, tileMoreLabel } from "../rj/tile";
import { RadioJavanPage } from "../rj/radiojavan-page";
import { SearchResults } from "../rj/search";
import { ArtistView } from "../rj/artist";
import { PlaylistView } from "../rj/playlist";
import { COPY } from "../copy";
import { PlayerBar } from "../components/player-bar";
import { canSaveRj, rjSongId, useRjSave } from "../rj/use-rj-save";

const playFromTracks = vi.hoisted(() => vi.fn());
// The page's player hook is static in this harness; the U6 page test sets
// the playing track here to render the bar's add key.
const playerSlot = vi.hoisted(() => ({ track: null as Track | null }));

vi.mock("../use-player", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../use-player")>();
  const player: PlayerApi = {
    get track() {
      return playerSlot.track;
    },
    mode: null,
    playing: false,
    position: 0,
    duration: 0,
    shuffle: false,
    repeat: "off",
    queueSize: 0,
    streamDegraded: false,
    nowPlayingOpen: false,
    playFromTracks,
    playPreview: vi.fn(),
    toggle: vi.fn(),
    seekTo: vi.fn(),
    next: vi.fn(),
    prev: vi.fn(),
    toggleShuffle: vi.fn(),
    cycleRepeat: vi.fn(),
    openNowPlaying: vi.fn(),
    closeNowPlaying: vi.fn(),
  };
  return { ...actual, usePlayer: () => player };
});

const ITEM: RjItem = {
  id: "160886",
  title: "Zakaria",
  artist: "Sasy",
  album: null,
  duration_sec: 266.616,
  cover_url: null,
  permalink: "Sasy-Zakaria",
  share_url: "https://rj.app/m/4qL5PDbl",
};

const ITEM_2: RjItem = {
  ...ITEM,
  id: "160887",
  title: "Tehran",
  artist: "Sasy",
};

const TRACK = rjTrack(ITEM);

function keyActivate(el: HTMLElement, key: "Enter" | " "): void {
  // native buttons only: Enter/Space is the browser's activation behavior
  expect(el.tagName).toBe("BUTTON");
  expect((el as HTMLButtonElement).type).toBe("button");
  fireEvent.keyDown(el, { key }); // must not cross-fire on its own
  fireEvent.click(el); // the click the browser emits for that key
}

beforeEach(() => {
  playFromTracks.mockClear();
  playerSlot.track = null;
  setTestInitData(null);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

describe("RjTile (R9: two exclusive real buttons)", () => {
  it("gives Play and More distinct accessible names", () => {
    const onPlay = vi.fn();
    const onMore = vi.fn();
    render(<RjTile track={TRACK} index={0} onPlay={onPlay} onMore={onMore} />);

    const play = screen.getByRole("button", { name: "Play Zakaria by Sasy" });
    const more = screen.getByRole("button", {
      name: "More about Zakaria by Sasy",
    });
    expect(play).not.toBe(more);
    expect(tileLabel(TRACK)).not.toBe(tileMoreLabel(TRACK));
  });

  it("has a non-interactive wrapper and exactly two controls", () => {
    render(
      <RjTile track={TRACK} index={0} onPlay={vi.fn()} onMore={vi.fn()} />,
    );
    const play = screen.getByRole("button", { name: /^Play / });
    const wrapper = play.closest(".tile") as HTMLElement;
    expect(wrapper).not.toBeNull();
    expect(wrapper.getAttribute("role")).toBeNull();
    expect(wrapper.hasAttribute("tabindex")).toBe(false);
    expect(within(wrapper).getAllByRole("button")).toHaveLength(2);
  });

  it("never cross-fires on click, Enter or Space", () => {
    setTestInitData("user_id=7");
    const onPlay = vi.fn();
    const onMore = vi.fn();
    render(<RjTile track={TRACK} index={0} onPlay={onPlay} onMore={onMore} />);
    const play = screen.getByRole("button", { name: /^Play / });
    const more = screen.getByRole("button", { name: /^More about / });

    fireEvent.click(play);
    expect(onPlay).toHaveBeenCalledTimes(1);
    expect(onMore).not.toHaveBeenCalled();

    keyActivate(play, "Enter");
    keyActivate(play, " ");
    expect(onPlay).toHaveBeenCalledTimes(3);
    expect(onMore).not.toHaveBeenCalled();

    fireEvent.click(more);
    expect(onMore).toHaveBeenCalledTimes(1);
    expect(onPlay).toHaveBeenCalledTimes(3);

    keyActivate(more, "Enter");
    keyActivate(more, " ");
    expect(onMore).toHaveBeenCalledTimes(3);
    expect(onPlay).toHaveBeenCalledTimes(3);
  });

  it("routes Play to More without initData (anonymous = sheet)", () => {
    setTestInitData(null);
    const onPlay = vi.fn();
    const onMore = vi.fn();
    render(<RjTile track={TRACK} index={0} onPlay={onPlay} onMore={onMore} />);
    const play = screen.getByRole("button", { name: /^Play / });

    fireEvent.click(play);
    keyActivate(play, "Enter");
    keyActivate(play, " ");

    expect(onMore).toHaveBeenCalledTimes(3);
    expect(onPlay).not.toHaveBeenCalled();
  });

  it("plays directly once initData exists", () => {
    setTestInitData("user_id=7");
    const onPlay = vi.fn();
    const onMore = vi.fn();
    render(<RjTile track={TRACK} index={0} onPlay={onPlay} onMore={onMore} />);

    fireEvent.click(screen.getByRole("button", { name: /^Play / }));
    expect(onPlay).toHaveBeenCalledTimes(1);
    expect(onMore).not.toHaveBeenCalled();
  });
});

describe("tile label contracts", () => {
  it("names Play with title and artist, More with its own prefix", () => {
    expect(tileLabel(TRACK)).toBe("Play Zakaria by Sasy");
    expect(tileMoreLabel(TRACK)).toBe("More about Zakaria by Sasy");
  });

  it("works without an artist", () => {
    const bare: Track = { ...TRACK, artist: "" };
    expect(tileLabel(bare)).toBe("Play Zakaria");
    expect(tileMoreLabel(bare)).toBe("More about Zakaria");
  });

  it("keeps the catalog stream route", () => {
    setTestInitData(null);
    expect(streamUrl(TRACK)).toBe("/api/rj/stream/160886");
  });
});

describe("RadioJavanPage instant play (R8)", () => {
  function stubBrowse(items: RjItem[]) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => ({
        ok: true,
        status: 200,
        json: async () =>
          url.includes("/api/rj/browse")
            ? { feed: "trending", page: 1, items }
            : { item: ITEM, saved: false, lyric: null },
      })),
    );
  }

  it("plays the visible Trending list and never opens the sheet", async () => {
    setTestInitData("user_id=7");
    stubBrowse([ITEM, ITEM_2]);
    render(<RadioJavanPage />);

    const plays = await screen.findAllByRole("button", { name: /^Play / });
    expect(plays).toHaveLength(2);

    fireEvent.click(plays[0]);

    expect(playFromTracks).toHaveBeenCalledTimes(1);
    const [list, index] = playFromTracks.mock.calls[0] as [Track[], number];
    expect(list.map((t) => t.track_key)).toEqual(["rj:160886", "rj:160887"]);
    expect(index).toBe(0);
    // instant play is the whole outcome — the sheet stays shut
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens the sheet from More without starting playback", async () => {
    setTestInitData("user_id=7");
    stubBrowse([ITEM, ITEM_2]);
    render(<RadioJavanPage />);

    const more = await screen.findAllByRole("button", { name: /^More about / });
    fireEvent.click(more[1]);

    const dialog = await screen.findByRole("dialog");
    expect(dialog.getAttribute("aria-labelledby")).toBe("rj-sheet-title");
    // More[1] must carry the second track, not an off-by-one neighbour
    expect(dialog.textContent).toContain("Tehran");
    expect(playFromTracks).not.toHaveBeenCalled();
  });
});

describe("the other three catalog lists (R8)", () => {
  function stub(urlMatch: string, payload: unknown) {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => ({
        ok: url.includes(urlMatch),
        status: url.includes(urlMatch) ? 200 : 404,
        json: async () => (url.includes(urlMatch) ? payload : {}),
      })),
    );
  }

  it("SearchResults plays its own songs list from the tapped index", async () => {
    setTestInitData("user_id=7");
    stub("/api/rj/search", {
      query: "Sasy",
      songs: [ITEM, ITEM_2],
      artists: [],
      playlists: [],
    });
    const onOpen = vi.fn();
    const onMore = vi.fn();
    render(
      <SearchResults
        query="Sasy"
        onOpen={onOpen}
        onMore={onMore}
        onOpenArtist={vi.fn()}
        onOpenPlaylist={vi.fn()}
        onClear={vi.fn()}
      />,
    );

    const plays = await screen.findAllByRole("button", { name: /^Play / });
    expect(plays).toHaveLength(2);
    fireEvent.click(plays[1]);
    expect(onMore).not.toHaveBeenCalled();
    const [list, index] = onOpen.mock.calls[0] as [Track[], number];
    expect(list.map((t) => t.track_key)).toEqual(["rj:160886", "rj:160887"]);
    expect(index).toBe(1);
  });

  it("ArtistView plays its own songs list from the tapped index", async () => {
    setTestInitData("user_id=7");
    stub("/api/rj/artist", {
      name: "Sasy",
      followers: 5,
      songs: [ITEM, ITEM_2],
    });
    const onOpenSong = vi.fn();
    const onMore = vi.fn();
    render(<ArtistView name="Sasy" onOpenSong={onOpenSong} onMore={onMore} />);

    const more = await screen.findAllByRole("button", { name: /^More about / });
    expect(more).toHaveLength(2);
    fireEvent.click(more[1]);
    expect(onOpenSong).not.toHaveBeenCalled();
    const [list, index] = onMore.mock.calls[0] as [Track[], number];
    expect(list.map((t) => t.track_key)).toEqual(["rj:160886", "rj:160887"]);
    expect(index).toBe(1);
  });

  it("PlaylistView plays its own items in order from the tapped index", async () => {
    setTestInitData("user_id=7");
    stub("/api/rj/playlist/", {
      id: "fa1b2a5c347f",
      title: "Best of Sasy",
      owner: "By Radio Javan",
      count: 2,
      items: [ITEM, ITEM_2],
    });
    const onOpenSong = vi.fn();
    const onMore = vi.fn();
    render(
      <PlaylistView
        id="fa1b2a5c347f"
        title="Best of Sasy"
        onOpenSong={onOpenSong}
        onMore={onMore}
      />,
    );

    const plays = await screen.findAllByRole("button", { name: /^Play / });
    expect(plays).toHaveLength(2);
    fireEvent.click(plays[1]);
    expect(onMore).not.toHaveBeenCalled();
    const [list, index] = onOpenSong.mock.calls[0] as [Track[], number];
    expect(list.map((t) => t.title)).toEqual(["Zakaria", "Tehran"]);
    expect(index).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// 002 U6 — the player add key and the shared save hook (R10/R13)
// ---------------------------------------------------------------------------

function jsonRes(payload: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => payload,
  };
}

async function settle(times = 8): Promise<void> {
  for (let i = 0; i < times; i += 1) {
    await act(async () => {
      await Promise.resolve();
    });
  }
}

async function tick(ms: number): Promise<void> {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
  await settle();
}

const DETAIL = { item: ITEM, saved: false, lyric: null };

function SaveHost({
  id,
  initialSaved,
}: {
  id: string | null;
  initialSaved?: boolean;
}) {
  const save = useRjSave(id, { initialSaved });
  return (
    <div>
      <span data-testid="state">{save.state}</span>
      <span data-testid="err">{save.error}</span>
      <button type="button" onClick={save.save}>
        save
      </button>
    </div>
  );
}

function state() {
  return screen.getByTestId("state").textContent;
}

describe("U7 copy pins", () => {
  it("names the add key and the 409 line", () => {
    expect(COPY.rjAddToMyMusic).toBe("Add to My music");
    expect(COPY.rjAlreadySaving).toBe(
      "Already saving — check My music in a moment.",
    );
  });

  it("names the details key with and without an artist", () => {
    expect(COPY.rjMoreAbout("Zakaria", "Sasy")).toBe(
      "More about Zakaria by Sasy",
    );
    expect(COPY.rjMoreAbout("Zakaria", "")).toBe("More about Zakaria");
  });

  it("derives the tile names from copy (R9)", () => {
    expect(tileLabel(TRACK)).toBe("Play Zakaria by Sasy");
    expect(tileMoreLabel(TRACK)).toBe(
      COPY.rjMoreAbout(TRACK.title, TRACK.artist),
    );
  });

  it("gives the player add key its exact accessible name (R13)", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(DETAIL)));

    render(
      <PlayerBar
        track={TRACK}
        mode="stream"
        playing={false}
        onToggle={vi.fn()}
        onOpen={vi.fn()}
        onToast={vi.fn()}
      />,
    );
    const key = screen.getByRole("button", { name: "Add to My music" });
    expect(key.tagName).toBe("BUTTON");
    expect(key.getAttribute("aria-label")).toBe(COPY.rjAddToMyMusic);
    expect(key.getAttribute("aria-pressed")).toBe("false");
    await settle();
  });
});

describe("rjSongId / canSaveRj (R10: catalog-only truth table)", () => {
  const libraryRj: Track = { ...TRACK, origin: "library" };
  const preview: Track = {
    ...TRACK,
    origin: "library",
    source: "spotify",
    has_stream: false,
  };
  const otherSource: Track = { ...TRACK, source: "youtube" };
  const noOrigin: Track = { ...TRACK, origin: undefined };
  const foreignKey: Track = { ...TRACK, track_key: "sid:9" };

  it("accepts a catalog RadioJavan track", () => {
    expect(TRACK.origin).toBe("catalog");
    expect(TRACK.source).toBe("radiojavan");
    expect(rjSongId(TRACK)).toBe("160886");
    expect(canSaveRj(TRACK)).toBe(true);
  });

  it("rejects a saved RadioJavan row (it is a library row)", () => {
    expect(libraryRj.source).toBe("radiojavan");
    expect(rjSongId(libraryRj)).toBeNull();
    expect(canSaveRj(libraryRj)).toBe(false);
  });

  it("rejects previews and other providers", () => {
    expect(canSaveRj(preview)).toBe(false);
    expect(canSaveRj(otherSource)).toBe(false);
    expect(canSaveRj(noOrigin)).toBe(false);
    expect(canSaveRj(foreignKey)).toBe(false);
  });

  it("rejects nothing playing", () => {
    expect(rjSongId(null)).toBeNull();
    expect(canSaveRj(null)).toBe(false);
  });
});

describe("useRjSave (R10)", () => {
  it("probes on mount and seeds saved from the detail", async () => {
    setTestInitData("user_id=7");
    const fetchMock = vi.fn(async (url: string) => {
      expect(url).toContain("/api/rj/song/160886");
      expect(url).toContain("initData=");
      return jsonRes({ ...DETAIL, saved: true });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<SaveHost id="160886" />);
    expect(state()).toBe("idle");
    await settle();
    expect(state()).toBe("saved");
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("seeds initialSaved before the probe resolves", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal("fetch", vi.fn(() => new Promise(() => {})));

    render(<SaveHost id="160886" initialSaved />);
    expect(state()).toBe("saved");
    await settle();
    expect(state()).toBe("saved");
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1);
  });

  it("never probes anonymously; save() asks for Telegram", async () => {
    setTestInitData(null);
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    render(<SaveHost id="160886" />);
    await settle();
    expect(state()).toBe("idle");
    expect(fetchMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "save" }));
    expect(state()).toBe("error");
    expect(screen.getByTestId("err").textContent).toBe(COPY.rjSaveNeedsTelegram);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("maps the 409 active-save conflict to saving + the copy line", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "POST"
          ? jsonRes({ error: "Already saving one — wait for it to finish." }, 409)
          : jsonRes(DETAIL),
      ),
    );

    render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    expect(state()).toBe("saving");
    expect(screen.getByTestId("err").textContent).toBe(COPY.rjAlreadySaving);
  });

  it("runs the job: 202 then a done poll becomes saved", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "job-1" }, 202);
        if (url.includes("/api/rj/save/job-1")) {
          expect(url).toContain("initData=");
          return jsonRes({ state: "done", track_key: "rj:160886", error: null });
        }
        return jsonRes(DETAIL);
      }),
    );

    render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    expect(state()).toBe("saving");

    await tick(700);
    expect(state()).toBe("saved");
    expect(screen.getByTestId("err").textContent).toBe("");
  });

  it("surfaces the job's own error sentence", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "job-2" }, 202);
        if (url.includes("/api/rj/save/job-2")) {
          return jsonRes({
            state: "error",
            track_key: null,
            error: "This save failed. Try again.",
          });
        }
        return jsonRes(DETAIL);
      }),
    );

    render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    await tick(700);
    expect(state()).toBe("error");
    expect(screen.getByTestId("err").textContent).toBe(
      "This save failed. Try again.",
    );
  });

  it("keeps a running save when the same song's probe answers late", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    let releaseProbe: ((r: ReturnType<typeof jsonRes>) => void) | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "job-s" }, 202);
        if (url.includes("/api/rj/save/job-s")) {
          return jsonRes({ state: "downloading", track_key: null, error: null });
        }
        return new Promise<ReturnType<typeof jsonRes>>((resolve) => {
          releaseProbe = resolve;
        });
      }),
    );

    render(<SaveHost id="160886" />);
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    await tick(700);
    expect(state()).toBe("saving");

    // the probe that was in flight at tap time now says "not saved yet":
    // it must not hand the key back mid-job
    releaseProbe!(jsonRes({ ...DETAIL, saved: false }));
    await settle();
    expect(state()).toBe("saving");
  });

  it("stops waiting after a 409 and opens the key again", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "POST"
          ? jsonRes({ error: "Already saving one — wait for it." }, 409)
          : jsonRes({ ...DETAIL, saved: false }),
      ),
    );

    render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    expect(state()).toBe("saving");
    expect(screen.getByTestId("err").textContent).toBe(COPY.rjAlreadySaving);

    await tick(3000 * 40 + 3000);
    expect(state()).toBe("idle");
    expect(screen.getByTestId("err").textContent).toBe(COPY.rjAlreadySaving);
  });

  it("drops a late poll from the previous track after an id change", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    let release: ((r: ReturnType<typeof jsonRes>) => void) | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "job-a" }, 202);
        if (url.includes("/api/rj/save/job-a")) {
          return new Promise<ReturnType<typeof jsonRes>>((resolve) => {
            release = resolve;
          });
        }
        if (url.includes("/api/rj/song/160887")) {
          return jsonRes({ ...DETAIL, item: ITEM_2, saved: true });
        }
        return jsonRes(DETAIL);
      }),
    );

    const view = render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    await tick(700); // the first poll is now in flight

    view.rerender(<SaveHost id="160887" />);
    await settle();
    expect(state()).toBe("saved"); // the new track's probe

    release!(jsonRes({ state: "error", track_key: null, error: "stale" }));
    await settle();
    expect(state()).toBe("saved");
    expect(screen.getByTestId("err").textContent).toBe("");
  });

  it("writes no state after unmount (late poll is dropped)", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    let release: ((r: ReturnType<typeof jsonRes>) => void) | null = null;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "job-u" }, 202);
        if (url.includes("/api/rj/save/job-u")) {
          return new Promise<ReturnType<typeof jsonRes>>((resolve) => {
            release = resolve;
          });
        }
        return jsonRes(DETAIL);
      }),
    );
    const errSpy = vi.spyOn(console, "error").mockImplementation(() => {});

    const view = render(<SaveHost id="160886" />);
    await settle();
    fireEvent.click(screen.getByRole("button", { name: "save" }));
    await settle();
    await tick(700);
    expect(release).not.toBeNull();

    view.unmount();
    release!(jsonRes({ state: "done", track_key: "rj:160886", error: null }));
    for (let i = 0; i < 8; i += 1) await Promise.resolve();

    expect(errSpy).not.toHaveBeenCalled();
    errSpy.mockRestore();
  });
});

describe("PlayerBar add key (R10)", () => {
  function bar(track: Track | null, onToast = vi.fn()) {
    return render(
      <PlayerBar
        track={track}
        mode={track ? "stream" : null}
        playing={false}
        onToggle={vi.fn()}
        onOpen={vi.fn()}
        onToast={onToast}
      />,
    );
  }

  it("shows only for a catalog RadioJavan track", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes(DETAIL)));

    const view = bar(TRACK);
    expect(
      screen.getByRole("button", { name: COPY.rjAddToMyMusic }),
    ).toBeTruthy();
    view.unmount();

    bar({ ...TRACK, origin: "library" });
    expect(screen.queryByRole("button", { name: COPY.rjAddToMyMusic })).toBeNull();
    cleanup();

    bar({ ...TRACK, origin: "library", source: "spotify", has_stream: false });
    expect(screen.queryByRole("button", { name: COPY.rjAddToMyMusic })).toBeNull();
    cleanup();

    bar(null);
    expect(screen.queryByRole("button", { name: COPY.rjAddToMyMusic })).toBeNull();
    await settle();
  });

  it("reads aria-pressed once the probe reports saved", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes({ ...DETAIL, saved: true })));

    bar(TRACK);
    const key = screen.getByRole("button", { name: COPY.rjAddToMyMusic });
    expect(key.getAttribute("aria-pressed")).toBe("false");
    await settle();
    expect(key.getAttribute("aria-pressed")).toBe("true");
  });

  it("saves on tap and toasts rjSavedToast only once the job is done", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") return jsonRes({ job_id: "pb-1" }, 202);
        if (url.includes("/api/rj/save/pb-1")) {
          return jsonRes({ state: "done", track_key: "rj:160886", error: null });
        }
        return jsonRes(DETAIL);
      }),
    );
    const onToast = vi.fn();

    bar(TRACK, onToast);
    await settle();
    const key = screen.getByRole("button", { name: COPY.rjAddToMyMusic });
    fireEvent.click(key);
    await settle();

    expect(onToast).not.toHaveBeenCalled();
    expect(key.getAttribute("aria-pressed")).toBe("false");

    await tick(700);
    expect(key.getAttribute("aria-pressed")).toBe("true");
    expect(onToast).toHaveBeenCalledTimes(1);
    expect(onToast).toHaveBeenCalledWith(COPY.rjSavedToast);
  });

  it("still toasts the success after an earlier failure toast", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    let posts = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          posts += 1;
          return posts === 1
            ? jsonRes({ error: "This save failed. Try again." }, 500)
            : jsonRes({ job_id: "pb-2" }, 202);
        }
        if (url.includes("/api/rj/save/pb-2")) {
          return jsonRes({ state: "done", track_key: "rj:160886", error: null });
        }
        return jsonRes(DETAIL);
      }),
    );
    const onToast = vi.fn();

    bar(TRACK, onToast);
    await settle();
    const key = screen.getByRole("button", { name: COPY.rjAddToMyMusic });
    fireEvent.click(key);
    await settle();
    expect(onToast).toHaveBeenLastCalledWith("This save failed. Try again.");

    fireEvent.click(key);
    await settle();
    await tick(700);
    expect(key.getAttribute("aria-pressed")).toBe("true");
    expect(onToast).toHaveBeenLastCalledWith(COPY.rjSavedToast);
  });

  it("shows the 409 copy and re-reads the song until the save lands", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    let saved = false;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          return jsonRes({ error: "Already saving one — wait." }, 409);
        }
        return jsonRes({ ...DETAIL, saved });
      }),
    );
    const onToast = vi.fn();

    bar(TRACK, onToast);
    await settle();
    const key = screen.getByRole("button", { name: COPY.rjAddToMyMusic });
    fireEvent.click(key);
    await settle();
    expect(onToast).toHaveBeenCalledWith(COPY.rjAlreadySaving);
    expect((key as HTMLButtonElement).disabled).toBe(true);

    saved = true; // the other save finishes
    await tick(3000);
    expect(key.getAttribute("aria-pressed")).toBe("true");
  });

  it("stays silent when the probe already finds the row saved", async () => {
    setTestInitData("user_id=7");
    vi.stubGlobal("fetch", vi.fn(async () => jsonRes({ ...DETAIL, saved: true })));
    const onToast = vi.fn();

    bar(TRACK, onToast);
    await settle();

    expect(
      screen
        .getByRole("button", { name: COPY.rjAddToMyMusic })
        .getAttribute("aria-pressed"),
    ).toBe("true");
    expect(onToast).not.toHaveBeenCalled();
  });

  it("tells an anonymous tap to open Telegram and sends nothing", async () => {
    setTestInitData(null);
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const onToast = vi.fn();

    bar(TRACK, onToast);
    fireEvent.click(screen.getByRole("button", { name: COPY.rjAddToMyMusic }));
    await settle();

    expect(onToast).toHaveBeenCalledWith(COPY.rjSaveNeedsTelegram);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("RadioJavanPage player add key (R10)", () => {
  it("probes, saves and toasts while playback keeps running", async () => {
    vi.useFakeTimers();
    setTestInitData("user_id=7");
    playerSlot.track = TRACK;
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") return jsonRes({ job_id: "page-1" }, 202);
      if (url.includes("/api/rj/save/page-1")) {
        return jsonRes({ state: "done", track_key: "rj:160886", error: null });
      }
      if (url.includes("/api/rj/song/")) return jsonRes(DETAIL);
      return jsonRes({ feed: "trending", page: 1, items: [ITEM, ITEM_2] });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<RadioJavanPage />);
    await settle();

    const key = screen.getByRole("button", { name: COPY.rjAddToMyMusic });
    fireEvent.click(key);
    await settle();
    await tick(700);

    expect(key.getAttribute("aria-pressed")).toBe("true");
    expect(screen.getByRole("status").textContent).toBe(COPY.rjSavedToast);
    // playback is untouched: no play call, no Now Playing, no sheet
    expect(playFromTracks).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();
    // the probe ran against the catalog id, and one save job was posted
    const urls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(urls.some((u) => u.includes("/api/rj/song/160886"))).toBe(true);
    expect(
      fetchMock.mock.calls.filter(
        ([, init]) => (init as RequestInit | undefined)?.method === "POST",
      ),
    ).toHaveLength(1);
  });
});

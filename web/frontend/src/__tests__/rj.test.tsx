// 002 U5 — the tile's two controls (R8/R9) and the page's instant play (R8).
//
// The tile is a non-interactive wrapper around two native buttons, so a
// browser gives Enter/Space to each control for free. jsdom does not
// synthesize a native button's key activation, so `keyActivate` pins the DOM
// guarantee (<button type="button">) and replays the click the browser emits
// for that key; the two handlers must never see each other's activation.
import {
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

const playFromTracks = vi.hoisted(() => vi.fn());

vi.mock("../use-player", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../use-player")>();
  const player: PlayerApi = {
    track: null,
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
  setTestInitData(null);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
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

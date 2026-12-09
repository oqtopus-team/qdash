import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import { INBOX_SEARCH_DEFAULTS, inboxSearchSchema, useInboxUrlState } from "../useInboxUrlState";

describe("inboxSearchSchema", () => {
  it("reads the filter and page from the URL", () => {
    expect(inboxSearchSchema.parse(parseSearch("?filter=unread&page=3"))).toEqual({
      filter: "unread",
      page: 3,
    });
  });

  it.each(["", "?filter=bogus&page=0", "?filter=unread&filter=all&page=x", "?page=-1"])(
    "reads %j as the defaults instead of failing",
    (search) => {
      expect(inboxSearchSchema.parse(parseSearch(search))).toEqual(INBOX_SEARCH_DEFAULTS);
    },
  );

  it("reads its own output unchanged, as a navigation hands it back", () => {
    expect(inboxSearchSchema.parse({ filter: "unread", page: 2 })).toEqual({
      filter: "unread",
      page: 2,
    });
    expect(inboxSearchSchema.parse(INBOX_SEARCH_DEFAULTS)).toEqual(INBOX_SEARCH_DEFAULTS);
  });
});

async function setup(search: string) {
  const state: { current: ReturnType<typeof useInboxUrlState> | null } = { current: null };
  function Probe() {
    state.current = useInboxUrlState();
    return null;
  }
  const view = await renderAtRoute(<Probe />, {
    url: `/inbox${search}`,
    path: "/inbox",
    validateSearch: inboxSearchSchema,
    searchDefaults: INBOX_SEARCH_DEFAULTS,
  });
  const result = () => {
    if (!state.current) throw new Error("Probe did not render");
    return state.current;
  };
  const lastUpdate = () => view.urlUpdates[view.urlUpdates.length - 1];
  return { ...view, result, lastUpdate };
}

describe("useInboxUrlState", () => {
  it("shows everything on the first page without params", async () => {
    expect((await setup("")).result()).toMatchObject({ filter: "all", page: 1 });
  });

  it.each(["?filter=bogus", "?page=0", "?page=abc", "?page=-3"])(
    "reads %j as the defaults",
    async (search) => {
      expect((await setup(search)).result()).toMatchObject({ filter: "all", page: 1 });
    },
  );

  it("adds a history entry per change and leaves defaults out of the URL", async () => {
    const { result, lastUpdate, urlUpdates } = await setup("?page=2");

    act(() => result().setFilter("unread"));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?filter=unread", history: "push" }),
    );
    expect(result()).toMatchObject({ filter: "unread", page: 1 });

    act(() => result().setPage(3));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?filter=unread&page=3", history: "push" }),
    );

    act(() => result().setFilter("all"));
    await waitFor(() => expect(lastUpdate()).toEqual({ searchStr: "", history: "push" }));
    expect(urlUpdates).toHaveLength(3);
  });

  it("replaces the URL when asked to correct the page", async () => {
    const { result, lastUpdate } = await setup("?filter=unread&page=9");

    act(() => result().setPage(1, { replace: true }));
    await waitFor(() =>
      expect(lastUpdate()).toEqual({ searchStr: "?filter=unread", history: "replace" }),
    );
  });

  it("restores the previous filter and page on Back", async () => {
    const { result, back } = await setup("?page=2");

    act(() => result().setFilter("unread"));
    await waitFor(() => expect(result().filter).toBe("unread"));

    await back();
    expect(result()).toMatchObject({ filter: "all", page: 2 });
  });

  it("keeps query params it does not own", async () => {
    const { result, lastUpdate } = await setup("?ref=menu");

    act(() => result().setPage(2));
    await waitFor(() => expect(lastUpdate()?.searchStr).toBe("?ref=menu&page=2"));
  });
});

import { act } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import { ADMIN_SEARCH_DEFAULTS, adminSearchSchema, useAdminUrlState } from "../useAdminUrlState";

describe("adminSearchSchema", () => {
  it.each(["users", "projects", "system", "plugins", "mcp-usage"])("restores %s", (tab) => {
    const search = adminSearchSchema.parse(parseSearch(`?tab=${tab}&tool=%28refused%29`));
    expect(search).toMatchObject({ tab, tool: "(refused)" });
    expect(adminSearchSchema.parse(search)).toEqual(search);
  });

  it("falls back per field for repeated keys and invalid options", () => {
    const parsed = adminSearchSchema.parse(
      parseSearch(
        "?tab=invalid&q=1&q=2&role=owner&defaultProject=no&range=1d&source=cli&sortBy=xx&tool=invalid&projectId=p2",
      ),
    );
    expect(parsed).toEqual({ ...ADMIN_SEARCH_DEFAULTS, projectId: "p2" });
  });
});

it("keeps tab filters across navigation and omits defaults when cleared", async () => {
  const state: { current?: ReturnType<typeof useAdminUrlState> } = {};
  function Probe() {
    state.current = useAdminUrlState();
    return null;
  }
  const { router, back, urlUpdates } = await renderAtRoute(<Probe />, {
    url: "/admin?project=p1#top",
    path: "/admin",
    validateSearch: adminSearchSchema,
    searchDefaults: ADMIN_SEARCH_DEFAULTS,
  });
  await act(async () => {
    state.current?.update({ role: "admin", defaultProject: "with" });
  });
  await act(async () => {
    state.current?.update({
      tab: "mcp-usage",
      range: "90d",
      source: "code_mode",
      tool: "qdash_list_chips",
    });
  });
  expect(router.state.location.search).toMatchObject({
    project: "p1",
    tab: "mcp-usage",
    role: "admin",
    defaultProject: "with",
    range: "90d",
    source: "code_mode",
    tool: "qdash_list_chips",
  });
  expect(router.state.location.hash).toBe("top");
  expect(urlUpdates[urlUpdates.length - 1]?.history).toBe("push");
  await back();
  expect(state.current?.search).toMatchObject({ tab: "users", role: "admin" });
  await act(async () => {
    state.current?.update({ role: "all", defaultProject: "all" });
  });
  expect(router.state.location.href).toBe("/admin?project=p1#top");
});

import { act, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { renderAtRoute } from "@/test/router";

import {
  SETTINGS_SEARCH_DEFAULTS,
  settingsSearchSchema,
  useSettingsUrlState,
} from "../useSettingsUrlState";

describe("settingsSearchSchema", () => {
  it("reads the tab from the URL", () => {
    expect(settingsSearchSchema.parse(parseSearch("?tab=project"))).toEqual({ tab: "project" });
  });

  it.each(["", "?tab=bogus", "?tab=project&tab=agent"])(
    "reads %j as the default tab instead of failing",
    (search) => {
      expect(settingsSearchSchema.parse(parseSearch(search))).toEqual(SETTINGS_SEARCH_DEFAULTS);
    },
  );
});

describe("useSettingsUrlState", () => {
  it("keeps the selected project when switching tabs", async () => {
    const state: { current: ReturnType<typeof useSettingsUrlState> | null } = { current: null };
    function Probe() {
      state.current = useSettingsUrlState();
      return null;
    }
    const { urlUpdates } = await renderAtRoute(<Probe />, {
      url: "/settings?project=p1&tab=project",
      path: "/settings",
      validateSearch: settingsSearchSchema,
      searchDefaults: SETTINGS_SEARCH_DEFAULTS,
    });

    act(() => state.current?.setTab("agent"));
    await waitFor(() => expect(state.current?.tab).toBe("agent"));
    act(() => state.current?.setTab("appearance"));
    await waitFor(() => expect(state.current?.tab).toBe("appearance"));

    expect(urlUpdates.map((update) => update.searchStr)).toEqual([
      "?project=p1&tab=agent",
      "?project=p1",
    ]);
  });
});

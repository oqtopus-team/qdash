import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";

import { SETTINGS_SEARCH_DEFAULTS, settingsSearchSchema } from "../useSettingsUrlState";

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

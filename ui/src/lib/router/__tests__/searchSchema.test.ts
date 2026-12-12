import { describe, expect, it } from "vite-plus/test";

import { parseSearch } from "@/lib/router/search";
import { searchFlag, searchPage } from "@/lib/router/searchSchema";

describe("searchPage", () => {
  it.each([
    ["2", 2],
    ["17", 17],
    // Leading digits, as nuqs's parseAsInteger read them.
    ["2.5", 2],
    ["2junk", 2],
    ["1e3", 1],
    // The typed value a navigation hands back to validateSearch.
    [2, 2],
    [3, 3],
  ])("reads %j as page %d", (value, page) => {
    expect(searchPage.parse(value)).toBe(page);
  });

  it.each([undefined, "", "0", "-4", "x", "9007199254740993", ["2", "3"], null, 0, 2.5, NaN])(
    "reads %j as page 1",
    (value) => {
      expect(searchPage.parse(value)).toBe(1);
    },
  );
});

describe("searchFlag", () => {
  it.each(["true", "TRUE", true])("reads %j as true", (value) => {
    expect(searchFlag.parse(value)).toBe(true);
  });

  it.each([undefined, "false", "yes", "1", "", false, ["true", "true"]])(
    "reads %j as false",
    (value) => {
      expect(searchFlag.parse(value)).toBe(false);
    },
  );

  it("reads what parseSearch keeps from the URL", () => {
    expect(searchFlag.parse(parseSearch("?flat=true").flat)).toBe(true);
  });
});

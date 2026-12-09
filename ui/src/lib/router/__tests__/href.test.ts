// @vitest-environment happy-dom
import { describe, expect, it } from "vite-plus/test";

import { hrefLocation } from "@/lib/router/href";

describe("hrefLocation", () => {
  it("splits an app href into path, search params and hash", () => {
    expect(hrefLocation("/execution/c1/e1?view=dag&qids=0,1#log")).toEqual({
      to: "/execution/c1/e1",
      search: { view: "dag", qids: "0,1" },
      hash: "log",
    });
  });

  it("keeps a plain path without search params or hash", () => {
    expect(hrefLocation("/chip")).toEqual({ to: "/chip", search: {}, hash: undefined });
  });

  it("keeps an external URL whole", () => {
    expect(hrefLocation("https://example.com/a?b=1")).toEqual({ to: "https://example.com/a?b=1" });
    expect(hrefLocation("mailto:ops@example.com")).toEqual({ to: "mailto:ops@example.com" });
  });

  it("stays on the current page and query string for a bare hash", () => {
    expect(hrefLocation("#notes")).toEqual({ to: ".", search: true, hash: "notes" });
  });

  it("escapes a literal dollar sign so it does not read as a route parameter", () => {
    expect(hrefLocation("/workflow/a$b").to).toBe("/workflow/a%24b");
  });
});

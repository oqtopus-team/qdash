import { isRedirect } from "@tanstack/react-router";
import { describe, expect, it } from "vite-plus/test";

import { movedTo } from "@/lib/router/movedTo";

/** The href a moved page's beforeLoad redirected to. */
function redirectHref(run: () => void): string | undefined {
  try {
    run();
  } catch (error) {
    if (isRedirect(error)) return error.options.href;
    throw error;
  }
  throw new Error("movedTo did not redirect");
}

describe("movedTo", () => {
  it("sends the page to its new path and keeps the query string", () => {
    const beforeLoad = movedTo("/config");
    expect(
      redirectHref(() => beforeLoad({ params: {}, location: { searchStr: "?path=a.yaml" } })),
    ).toBe("/config?path=a.yaml");
  });

  it("builds the new path from the old page's params", () => {
    const beforeLoad = movedTo<{ taskName: string }>(
      ({ taskName }) => `/knowledge/${encodeURIComponent(taskName)}`,
    );
    expect(
      redirectHref(() =>
        beforeLoad({ params: { taskName: "Check Rabi" }, location: { searchStr: "" } }),
      ),
    ).toBe("/knowledge/Check%20Rabi");
  });
});

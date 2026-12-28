// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { readTaskResultsViewMode, selectTaskResultsViewMode } from "../taskResultsViewMode";

const denied = () => {
  throw new DOMException("The operation is insecure.", "SecurityError");
};

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("with storage", () => {
  it("remembers the selected view for a URL that names none", () => {
    expect(readTaskResultsViewMode(new URLSearchParams())).toBe("compact");
    selectTaskResultsViewMode(new URLSearchParams(), "classic");
    expect(readTaskResultsViewMode(new URLSearchParams())).toBe("classic");
    expect(readTaskResultsViewMode(new URLSearchParams("view=compact"))).toBe("compact");
  });
});

it("reads compact where there is no window", () => {
  vi.stubGlobal("window", undefined);
  expect(readTaskResultsViewMode(new URLSearchParams())).toBe("compact");
  expect(readTaskResultsViewMode(new URLSearchParams("view=classic"))).toBe("classic");
});

describe("when the browser denies storage", () => {
  const getItem = vi.fn(denied);
  const setItem = vi.fn(denied);

  beforeEach(() => {
    getItem.mockClear();
    setItem.mockClear();
    vi.stubGlobal("localStorage", { getItem, setItem });
  });

  it("reads compact, or the view the URL names", () => {
    expect(readTaskResultsViewMode(new URLSearchParams())).toBe("compact");
    expect(getItem).toHaveBeenCalledOnce();
    expect(readTaskResultsViewMode(new URLSearchParams("view=classic"))).toBe("classic");
  });

  it("still returns the query string of the selected view", () => {
    const search = selectTaskResultsViewMode(new URLSearchParams("qid=3&view=classic"), "compact");
    expect(setItem).toHaveBeenCalledOnce();
    expect(search).toBe("qid=3&view=compact");
  });
});

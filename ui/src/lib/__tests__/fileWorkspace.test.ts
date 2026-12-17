import { AxiosError, AxiosHeaders } from "axios";
import { describe, expect, it } from "vite-plus/test";

import {
  isPermanentWorkspaceError,
  resolveWorkspaceImagePath,
  retryWorkspaceQuery,
} from "../fileWorkspace";

function httpError(status: number) {
  const config = { headers: new AxiosHeaders() };
  return new AxiosError(
    `Request failed with status code ${status}`,
    "ERR_BAD_REQUEST",
    config,
    null,
    {
      status,
      statusText: "",
      headers: {},
      config,
      data: { detail: "Not Found" },
    },
  );
}

describe("retryWorkspaceQuery", () => {
  it("never retries a permanent client error", () => {
    for (const status of [400, 401, 403, 404, 422]) {
      expect(isPermanentWorkspaceError(httpError(status))).toBe(true);
      expect(retryWorkspaceQuery(0, httpError(status))).toBe(false);
    }
  });

  it("retries server errors, timeouts, rate limits, and network failures up to three times", () => {
    for (const error of [httpError(500), httpError(503), httpError(408), httpError(429)]) {
      expect(isPermanentWorkspaceError(error)).toBe(false);
      expect(retryWorkspaceQuery(0, error)).toBe(true);
      expect(retryWorkspaceQuery(2, error)).toBe(true);
      expect(retryWorkspaceQuery(3, error)).toBe(false);
    }
    const networkError = new AxiosError("Network Error", "ERR_NETWORK");
    expect(retryWorkspaceQuery(0, networkError)).toBe(true);
    expect(retryWorkspaceQuery(0, new Error("boom"))).toBe(true);
  });
});

describe("resolveWorkspaceImagePath", () => {
  const taskDocument = "one_qubit_coarse/CheckRabi/task.md";

  it("resolves an image next to the Markdown file", () => {
    expect(resolveWorkspaceImagePath(taskDocument, "./check_rabi_expected_1.png")).toBe(
      "one_qubit_coarse/CheckRabi/check_rabi_expected_1.png",
    );
    expect(resolveWorkspaceImagePath(taskDocument, "figures/q61.png")).toBe(
      "one_qubit_coarse/CheckRabi/figures/q61.png",
    );
  });

  it("follows parent directories inside the workspace", () => {
    expect(
      resolveWorkspaceImagePath(
        "one_qubit_coarse/CheckT1/examples/case.md",
        "../figures/a%20b.png",
      ),
    ).toBe("one_qubit_coarse/CheckT1/figures/a b.png");
  });

  it("leaves URLs, absolute paths, and escapes to the browser", () => {
    expect(resolveWorkspaceImagePath(taskDocument, "https://example.com/a.png")).toBeNull();
    expect(resolveWorkspaceImagePath(taskDocument, "data:image/png;base64,AAAA")).toBeNull();
    expect(resolveWorkspaceImagePath(taskDocument, "/api/executions/figure?path=x")).toBeNull();
    expect(resolveWorkspaceImagePath(taskDocument, "../../../outside.png")).toBeNull();
  });
});

// @vitest-environment happy-dom
import { afterEach, expect, it, vi } from "vite-plus/test";

import { getTaskResultFigure } from "@/client/task-result/task-result";

import { figurePreviewCache } from "../figureRenditionLoader";

vi.mock("@/client/task-result/task-result", () => ({
  getTaskResultFigure: vi.fn(() => new Promise(() => undefined)),
}));

afterEach(() => {
  figurePreviewCache.setScope(null);
  vi.mocked(getTaskResultFigure).mockClear();
});

it.each([
  ["a pinned project", "project-a", { timeout: 15_000, headers: { "X-Project-Id": "project-a" } }],
  ["no project", null, { timeout: 15_000 }],
])("limits how long a figure request may take with %s", (_label, projectId, options) => {
  figurePreviewCache.setScope("scope", projectId);
  const request = { taskId: "task-1", version: "1", figureIndex: 2, variant: "preview" } as const;
  figurePreviewCache.subscribe("scope", request, () => undefined);

  expect(getTaskResultFigure).toHaveBeenCalledExactlyOnceWith(
    "task-1",
    2,
    { variant: "preview" },
    options,
    expect.any(AbortSignal),
  );
});

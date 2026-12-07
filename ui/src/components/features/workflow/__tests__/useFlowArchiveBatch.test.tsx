import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useFlowArchiveBatch } from "@/components/features/workflow/useFlowArchiveBatch";

const PROJECT_STORAGE_KEY = "qdash_current_project_id";

const mocks = vi.hoisted(() => ({
  archiveFlow: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

vi.mock("@/client/flow/flow", () => ({
  archiveFlow: mocks.archiveFlow,
  getListFlowsQueryKey: () => ["/flows"],
}));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, error: mocks.toastError }),
}));

function renderBatch(onDone?: (changed: string[]) => void) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return { client, ...renderHook(() => useFlowArchiveBatch({ onDone }), { wrapper }) };
}

beforeEach(() => {
  mocks.archiveFlow.mockImplementation(async (name: string, body: { archived: boolean }) => ({
    data: { name, is_archived: body.archived, paused_schedules: 0, message: "ok" },
  }));
});

afterEach(() => {
  localStorage.clear();
  vi.clearAllMocks();
});

describe("useFlowArchiveBatch", () => {
  it("sends every archive of a batch to the project selected when it started", async () => {
    localStorage.setItem(PROJECT_STORAGE_KEY, "project-a");
    mocks.archiveFlow.mockImplementation(async (name: string, body: { archived: boolean }) => {
      // The user switches projects while the batch is still running.
      localStorage.setItem(PROJECT_STORAGE_KEY, "project-b");
      return { data: { name, is_archived: body.archived, paused_schedules: 0, message: "ok" } };
    });
    const onDone = vi.fn();
    const { result } = renderBatch(onDone);

    act(() => result.current.archive(["first", "second"]));

    await waitFor(() => expect(onDone).toHaveBeenCalledWith(["first", "second"]));
    const request = {
      headers: { "Content-Type": "application/json", "X-Project-Id": "project-a" },
    };
    expect(mocks.archiveFlow.mock.calls).toEqual([
      ["first", { archived: true }, request],
      ["second", { archived: true }, request],
    ]);
  });

  it("refreshes the cached workflows before reporting the batch done", async () => {
    const order: string[] = [];
    const { client, result } = renderBatch(() => order.push("done"));
    const invalidate = client.invalidateQueries.bind(client);
    vi.spyOn(client, "invalidateQueries").mockImplementation(async (...args) => {
      await invalidate(...args);
      order.push("invalidated");
    });

    act(() => result.current.restore(["my_flow"]));

    await waitFor(() => expect(order).toContain("done"));
    expect(order[order.length - 1]).toBe("done");
    expect(order.filter((step) => step === "invalidated").length).toBeGreaterThan(0);
  });
});

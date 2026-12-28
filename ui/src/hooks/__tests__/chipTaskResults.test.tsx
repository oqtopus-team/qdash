import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useCouplingTaskResults } from "@/hooks/useCouplingTaskResults";
import { useQubitTaskResults } from "@/hooks/useQubitTaskResults";

const { customInstance } = vi.hoisted(() => ({ customInstance: vi.fn() }));

vi.mock("@/lib/api/custom-instance", () => ({ customInstance }));

function wrapper({ children }: { children: ReactNode }) {
  return <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>;
}

const requests = () =>
  customInstance.mock.calls.map(([config]) => ({ url: config.url, params: config.params }));

beforeEach(() => {
  customInstance.mockReset();
  customInstance.mockResolvedValue({ data: { task_name: "CheckRabi", result: {} } });
});

afterEach(cleanup);

describe.each([
  ["qubits", useQubitTaskResults],
  ["couplings", useCouplingTaskResults],
] as const)("task results of %s", (kind, useTaskResults) => {
  it("reads the latest results as summaries only", async () => {
    const { result } = renderHook(
      () => useTaskResults({ chipId: "chip", task: "CheckRabi", selectedDate: "latest" }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.data).toBeDefined());

    expect(requests()).toEqual([
      {
        url: `/task-results/${kind}/latest/summary`,
        params: { chip_id: "chip", task: "CheckRabi" },
      },
    ]);
  });

  it("reads the results of a date in full", async () => {
    const { result } = renderHook(
      () => useTaskResults({ chipId: "chip", task: "CheckRabi", selectedDate: "20261201" }),
      { wrapper },
    );
    await waitFor(() => expect(result.current.data).toBeDefined());

    expect(requests()).toEqual([
      {
        url: `/task-results/${kind}/history`,
        params: expect.objectContaining({ chip_id: "chip", task: "CheckRabi", date: "20261201" }),
      },
    ]);
  });
});

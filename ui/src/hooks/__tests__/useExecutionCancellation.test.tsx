import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, expect, it } from "vite-plus/test";

import { useExecutionCancellation } from "@/hooks/useExecutionCancellation";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";

const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

afterEach(() => {
  cleanup();
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  setActiveProjectId(null);
});

it("reloads the execution's queries when the page was left before the answer", async () => {
  let answer: (() => void) | undefined;
  AXIOS_INSTANCE.defaults.adapter = async (config) => {
    await new Promise<void>((resolve) => (answer = resolve));
    return { data: {}, status: 200, statusText: "OK", headers: {}, config };
  };
  setActiveProjectId("project-1");
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  const { result, unmount } = renderHook(() => useExecutionCancellation("exec-1"), { wrapper });
  act(() => result.current.mutate({ flowRunId: "flow-1" }));
  await waitFor(() => expect(answer).toBeDefined());

  unmount();
  setActiveProjectId("project-2");
  const stale = [
    ["/executions", { chip_id: "64Q" }],
    ["/executions/exec-1"],
    ["browse", "project-1", "/executions", { chip_id: "64Q" }],
    ["browse", "project-1", "/executions/exec-1"],
  ];
  const otherProject = ["browse", "project-2", "/executions/exec-1"];
  for (const key of [...stale, otherProject]) client.setQueryData(key, "cached");
  answer?.();

  await waitFor(() =>
    expect(stale.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual(
      stale.map(() => true),
    ),
  );
  expect(client.getQueryState(otherProject)?.isInvalidated).toBe(false);
});

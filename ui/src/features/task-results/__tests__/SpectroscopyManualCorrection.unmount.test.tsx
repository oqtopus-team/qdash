import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vite-plus/test";

import { getGetChipQubitQueryKey } from "@/client/chip/chip";
import { SpectroscopyManualCorrection } from "@/features/task-results/SpectroscopyManualCorrection";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";

vi.mock("@/components/charts/PlotlyRenderer", () => ({ PlotlyRenderer: () => null }));

const originalAdapter = AXIOS_INSTANCE.defaults.adapter;

afterEach(() => {
  cleanup();
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  setActiveProjectId(null);
});

it("reloads the corrected result when the user left the page before the answer", async () => {
  let answer: (() => void) | undefined;
  AXIOS_INSTANCE.defaults.adapter = async (config) => {
    if (config.method !== "get") await new Promise<void>((resolve) => (answer = resolve));
    return { data: { task_id: "task-2" }, status: 200, statusText: "OK", headers: {}, config };
  };
  setActiveProjectId("project-1");
  const client = new QueryClient();
  const { unmount } = render(
    <QueryClientProvider client={client}>
      <SpectroscopyManualCorrection
        chipId="chip-1"
        qid="Q00"
        taskId="task-1"
        taskName="CheckResonatorSpectroscopy"
        outputParameters={{ resonator_frequency: { value: 10.1, unit: "GHz" } }}
        jsonFigurePaths={[]}
      />
    </QueryClientProvider>,
  );
  fireEvent.click(screen.getByRole("button", { name: /Correct values/ }));
  fireEvent.change(screen.getByLabelText(/readout_frequency/), { target: { value: "10.3" } });
  const review = screen.getByRole("button", { name: "Review changes" });
  await waitFor(() => expect(review).toBeEnabled());
  fireEvent.click(review);
  fireEvent.click(
    within(await screen.findByRole("dialog")).getByRole("button", { name: "Update DB" }),
  );
  await waitFor(() => expect(answer).toBeDefined());

  unmount();
  setActiveProjectId("project-2");
  const stale = [
    getGetChipQubitQueryKey("chip-1", "Q00"),
    ["/task-results", { limit: 5 }],
    ["/tasks/task-1/result"],
    ["browse", "project-1", "/task-results", { limit: 50 }],
    ["browse", "project-1", "/tasks/task-1/result"],
  ];
  const otherProject = ["browse", "project-2", "/tasks/task-1/result"];
  for (const key of [...stale, otherProject]) client.setQueryData(key, "cached");
  answer?.();

  await waitFor(() =>
    expect(stale.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual(
      stale.map(() => true),
    ),
  );
  expect(client.getQueryState(otherProject)?.isInvalidated).toBe(false);
});

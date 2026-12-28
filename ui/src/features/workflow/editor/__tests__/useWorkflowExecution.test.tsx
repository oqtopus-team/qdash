import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, screen, waitFor } from "@testing-library/react";
import type { AxiosAdapter } from "axios";
import { afterEach, expect, it, vi } from "vite-plus/test";

import type { JourneyContext } from "@/features/first-calibration/useFirstCalibrationJourney";
import { AXIOS_INSTANCE } from "@/lib/api/custom-instance";
import { setActiveProjectId } from "@/lib/auth/session";
import { renderWithRouter } from "@/test/router";

import { useWorkflowExecution } from "../useWorkflowExecution";

vi.mock("@/components/ui/Toast", () => {
  const toast = { success: vi.fn(), error: vi.fn() };
  return { useToast: () => toast };
});

const originalAdapter = AXIOS_INSTANCE.defaults.adapter;
const onRunStopped = () => undefined;
const context: JourneyContext = {
  isCurrent: () => true,
  followsSubmittedJourney: () => false,
  record: () => null,
} as Partial<JourneyContext> as JourneyContext;

function Editor() {
  const { executeMutation, cancelRun, cancelMutation, lastExecutionId } = useWorkflowExecution({
    onRunStopped,
  });
  return (
    <div>
      <p data-testid="run">{lastExecutionId ?? "none"}</p>
      <p data-testid="cancel">{cancelMutation.status}</p>
      <button
        type="button"
        onClick={() => executeMutation.mutate({ name: "flow", data: { parameters: {} }, context })}
      >
        Run
      </button>
      <button type="button" onClick={cancelRun}>
        Cancel
      </button>
    </div>
  );
}

afterEach(() => {
  cleanup();
  AXIOS_INSTANCE.defaults.adapter = originalAdapter;
  setActiveProjectId(null);
});

it("reloads the cancelled run's lists and detail in the project it was cancelled in", async () => {
  const adapter: AxiosAdapter = async (config) => {
    const respond = (data: unknown) => ({
      data,
      status: 200,
      statusText: "OK",
      headers: {},
      config,
    });
    if (config.method === "get") return respond({ status: "running", lock: true });
    if (config.url?.includes("cancel")) {
      // The user opens another project before the answer arrives.
      setActiveProjectId("project-2");
      return respond({});
    }
    return respond({ execution_id: "exec-1", flow_run_id: "flow-run-1" });
  };
  AXIOS_INSTANCE.defaults.adapter = adapter;
  setActiveProjectId("project-1");
  const client = new QueryClient();
  renderWithRouter(
    <QueryClientProvider client={client}>
      <Editor />
    </QueryClientProvider>,
  );
  act(() => screen.getByRole("button", { name: "Run" }).click());
  await waitFor(() => expect(screen.getByTestId("run").textContent).toBe("exec-1"));

  const stale = [
    ["/executions", { chip_id: "64Q" }],
    ["/executions/groups", { chip_id: "64Q" }, "project-1"],
    ["browse", "project-1", "/executions", { chip_id: "64Q" }],
    ["browse", "project-1", "/executions/exec-1"],
  ];
  const otherProject = ["browse", "project-2", "/executions/exec-1"];
  for (const key of [...stale, otherProject]) client.setQueryData(key, "cached");

  act(() => screen.getByRole("button", { name: "Cancel" }).click());

  await waitFor(() => expect(screen.getByTestId("cancel").textContent).toBe("success"));
  expect(stale.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual(
    stale.map(() => true),
  );
  expect(client.getQueryState(otherProject)?.isInvalidated).toBe(false);
});

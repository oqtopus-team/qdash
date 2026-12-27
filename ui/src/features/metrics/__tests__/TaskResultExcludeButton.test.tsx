import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import {
  getGetCouplingMetricSeriesQueryKey,
  getGetQubitMetricHistoryQueryKey,
  getGetQubitMetricSeriesQueryKey,
} from "@/client/metrics/metrics";
import { TaskResultExcludeButton } from "@/features/metrics/TaskResultExcludeButton";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  setExcluded: vi.fn<(variables: unknown) => Promise<unknown>>(),
}));

vi.mock("@/client/task-result/task-result", async () => {
  const { useMutation } = await import("@tanstack/react-query");
  return {
    useSetTaskResultExcluded: () =>
      useMutation({ mutationFn: (variables: unknown) => mocks.setExcluded(variables) }),
  };
});

function renderButton(excluded = false) {
  const queryClient = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <TaskResultExcludeButton taskId="task-1" excluded={excluded} />
    </QueryClientProvider>,
  );
  return queryClient;
}

function openDialog() {
  fireEvent.click(screen.getByRole("button", { name: "Exclude this measurement" }));
  return screen.getByRole("dialog", { name: "Exclude this measurement" });
}

afterEach(() => {
  cleanup();
  mocks.setExcluded.mockReset();
});

describe("TaskResultExcludeButton", () => {
  it("excludes the measurement with the typed reason", async () => {
    mocks.setExcluded.mockResolvedValue({});
    renderButton();

    const dialog = openDialog();
    expect(dialog).toHaveAccessibleDescription(/Raw data is preserved/);
    expect(dialog.contains(document.activeElement)).toBe(true);
    await expectNoA11yViolations();

    fireEvent.change(within(dialog).getByLabelText("Reason (optional)"), {
      target: { value: "  Bad fit  " },
    });
    fireEvent.click(within(dialog).getByRole("button", { name: "Exclude" }));

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(mocks.setExcluded).toHaveBeenCalledWith({
      taskId: "task-1",
      data: { excluded: true, reason: "Bad fit" },
    });
  });

  it.each([
    ["excluding", false],
    ["restoring", true],
  ])("refreshes the metric series and history after %s", async (_label, excluded) => {
    mocks.setExcluded.mockResolvedValue({});
    const queryClient = renderButton(excluded);
    const metricKeys = [
      getGetQubitMetricSeriesQueryKey("64Q", "3", { metric: "t1" }),
      getGetCouplingMetricSeriesQueryKey("64Q", "0-1", { metric: "zx90_gate_fidelity" }),
      getGetQubitMetricHistoryQueryKey("64Q", "3", { metric: "t1" }),
    ];
    const unrelatedKey = ["/users/me"];
    for (const queryKey of [...metricKeys, unrelatedKey]) queryClient.setQueryData(queryKey, {});

    if (excluded) {
      fireEvent.click(screen.getByRole("button", { name: "Restore" }));
    } else {
      fireEvent.click(within(openDialog()).getByRole("button", { name: "Exclude" }));
    }

    await waitFor(() => {
      for (const queryKey of metricKeys) {
        expect(queryClient.getQueryState(queryKey)?.isInvalidated).toBe(true);
      }
    });
    expect(queryClient.getQueryState(unrelatedKey)?.isInvalidated).toBe(false);
    if (!excluded) await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  it("closes on Escape without excluding", async () => {
    renderButton();

    fireEvent.keyDown(openDialog(), { key: "Escape" });

    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(mocks.setExcluded).not.toHaveBeenCalled();
  });

  it("locks the dialog while the exclusion is pending", async () => {
    let finish: () => void = () => undefined;
    mocks.setExcluded.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({});
        }),
    );
    renderButton();

    const dialog = openDialog();
    const confirm = within(dialog).getByRole("button", { name: "Exclude" });
    fireEvent.click(confirm);

    await waitFor(() => expect(confirm).toBeDisabled());
    expect(within(dialog).getByRole("button", { name: "Cancel" })).toBeDisabled();
    expect(within(dialog).getByLabelText("Reason (optional)")).toBeDisabled();
    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    finish();
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });
});

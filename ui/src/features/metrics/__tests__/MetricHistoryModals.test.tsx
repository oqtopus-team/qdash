import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CouplingMetricHistoryModal } from "@/features/metrics/CouplingMetricHistoryModal";
import { QubitMetricHistoryModal } from "@/features/metrics/QubitMetricHistoryModal";

const mocks = vi.hoisted(() => {
  const point = (executionId: string, timestamp: string, value: number) => ({
    value,
    execution_id: executionId,
    task_id: `task-${executionId}`,
    timestamp,
    calibrated_at: null,
    name: "CheckRabi",
    // Only the older result is excluded from metrics.
    excluded: executionId === "exec-old",
    excluded_reason: executionId === "exec-old" ? "Bad fit" : "",
  });
  const executionTask = (executionId: string, qid: string) => ({
    task_id: `task-${executionId}`,
    name: "CheckRabi",
    status: "completed",
    qid,
    input_parameters: { drive: { value: `in-${executionId}` } },
    output_parameters: { t1: { value: `out-${executionId}` } },
  });
  return {
    point,
    executionTask,
    qubitSeries: vi.fn(),
    couplingSeriesCalls: [] as string[],
    executionCalls: [] as string[],
    memo: vi.fn(),
  };
});

vi.mock("@/client/metrics/metrics", () => ({
  useGetQubitMetricSeries: (chipId: string, qid: string, params: unknown) => {
    mocks.qubitSeries(chipId, qid, params);
    return {
      data: {
        data: {
          points: [
            mocks.point("exec-new", "2026-11-10T00:00:00Z", 1),
            mocks.point("exec-old", "2026-11-01T00:00:00Z", 2),
          ],
        },
      },
      isLoading: false,
      isError: false,
    };
  },
  useGetCouplingMetricSeries: (_chipId: string, couplingId: string) => {
    mocks.couplingSeriesCalls.push(couplingId);
    // Only the forward direction has points, so reversing shows the empty state.
    return {
      data: {
        data: {
          points:
            couplingId === "0-1"
              ? [
                  mocks.point("exec-new", "2026-11-10T00:00:00Z", 0.9),
                  mocks.point("exec-old", "2026-11-01T00:00:00Z", 0.8),
                ]
              : [],
        },
      },
      isLoading: false,
      isError: false,
    };
  },
}));
vi.mock("@/client/execution/execution", () => ({
  useGetExecution: (executionId: string) => {
    mocks.executionCalls.push(executionId);
    return {
      data: {
        data: {
          task: [mocks.executionTask(executionId, "3"), mocks.executionTask(executionId, "0-1")],
        },
      },
      isLoading: false,
      isError: false,
    };
  },
}));
vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({ openMiniChat: vi.fn() }),
}));
vi.mock("@/hooks/useManualOverrides", () => ({ useManualOverrides: () => ({}) }));
// Render the history and details columns once instead of the mobile and desktop copies.
vi.mock("@/features/task-history/ExecutionHistoryModalContent", () => ({
  ExecutionHistoryModalContent: ({
    history,
    details,
    topContent,
  }: {
    history: ReactNode;
    details: ReactNode;
    topContent?: ReactNode;
  }) => (
    <div>
      {topContent}
      {history}
      {details}
    </div>
  ),
}));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/features/task-results/TaskResultFigure", () => ({
  TaskResultFigure: () => null,
}));
vi.mock("@/features/metrics/ParametersTable", () => ({
  ParametersTable: ({ title, parameters }: { title: string; parameters: object }) => (
    <section aria-label={title}>{JSON.stringify(parameters)}</section>
  ),
}));
vi.mock("@/features/metrics/TaskResultMemo", () => ({
  TaskResultMemo: () => {
    mocks.memo();
    return null;
  },
}));
vi.mock("@/features/metrics/TaskResultExcludeButton", () => ({
  TaskResultExcludeButton: (props: {
    taskId: string;
    excluded: boolean;
    excludedReason?: string;
  }) => (
    <output aria-label="Exclusion">
      {`${props.taskId}:${props.excluded}:${props.excludedReason}`}
    </output>
  ),
}));
vi.mock("@/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));
vi.mock("@/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: () => null,
}));
vi.mock("@/features/provenance/ParameterLineageDialog", () => ({
  LineageButton: ({ children }: { children: ReactNode }) => (
    <button type="button">{children}</button>
  ),
}));

function last(values: string[]): string | undefined {
  return values[values.length - 1];
}

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  mocks.couplingSeriesCalls.length = 0;
  mocks.executionCalls.length = 0;
});

describe("QubitMetricHistoryModal", () => {
  it("reads the compact series of the metric", () => {
    render(<QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="us" />);

    expect(mocks.qubitSeries).toHaveBeenLastCalledWith("64Q", "3", {
      metric: "t1",
      limit: 100,
      within_days: 365,
    });
  });

  it("loads the parameters of the selected task only", () => {
    render(<QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="us" />);

    expect(screen.getByLabelText("Input Parameters")).toHaveTextContent("in-exec-new");
    expect(screen.getByLabelText("Output Parameters")).toHaveTextContent("out-exec-new");
    expect(mocks.executionCalls).not.toContain("exec-old");

    fireEvent.click(screen.getByText("#2").closest("button")!);

    expect(last(mocks.executionCalls)).toBe("exec-old");
    expect(screen.getByLabelText("Input Parameters")).toHaveTextContent("in-exec-old");
    expect(screen.getByLabelText("Output Parameters")).toHaveTextContent("out-exec-old");
  });

  it("shows the exclusion state of the points", () => {
    render(<QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="us" />);

    const excludedRow = screen.getByText("#2").closest("button")!;
    expect(screen.getAllByText("Excluded")).toHaveLength(1);
    expect(excludedRow).toHaveTextContent("Excluded");
    expect(screen.getByLabelText("Exclusion")).toHaveTextContent("task-exec-new:false:");

    fireEvent.click(excludedRow);

    expect(screen.getByLabelText("Exclusion")).toHaveTextContent("task-exec-old:true:Bad fit");
  });

  it("selects the newest execution and shows result notes", () => {
    render(<QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="us" />);

    expect(screen.getByText("2 executions with t1")).not.toBeNull();
    expect(last(mocks.executionCalls)).toBe("exec-new");
    expect(mocks.memo).toHaveBeenCalled();
    expect(screen.queryByTitle(/Switch to/)).toBeNull();
  });

  it("keeps the selected execution when the qubit ID changes", () => {
    const { rerender } = render(
      <QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="us" />,
    );
    fireEvent.click(screen.getByText("#2").closest("button")!);
    expect(last(mocks.executionCalls)).toBe("exec-old");

    rerender(<QubitMetricHistoryModal chipId="64Q" qid="4" metricName="t1" metricUnit="us" />);

    expect(last(mocks.executionCalls)).toBe("exec-old");
  });
});

describe("CouplingMetricHistoryModal", () => {
  function renderCoupling() {
    render(
      <CouplingMetricHistoryModal
        chipId="64Q"
        couplingId="0-1"
        metricName="zx90_gate_fidelity"
        metricUnit="%"
      />,
    );
  }

  it("shows the direction toggle and no result notes", () => {
    renderCoupling();

    expect(screen.getByTitle("Switch to 1-0")).not.toBeNull();
    expect(screen.getByText("2 executions with zx90_gate_fidelity")).not.toBeNull();
    expect(mocks.memo).not.toHaveBeenCalled();
  });

  it("refetches the reversed direction and keeps the toggle in the empty state", () => {
    renderCoupling();
    fireEvent.click(screen.getByTitle("Switch to 1-0"));

    expect(last(mocks.couplingSeriesCalls)).toBe("1-0");
    expect(
      screen.getByText(/No zx90_gate_fidelity history available for 1-0 in the last 365 days/),
    ).not.toBeNull();
    expect(screen.getByTitle("Switch to 0-1")).not.toBeNull();
  });

  it("clears the selected execution when the direction changes and back", () => {
    renderCoupling();
    fireEvent.click(screen.getByText("#2").closest("button")!);
    expect(last(mocks.executionCalls)).toBe("exec-old");

    fireEvent.click(screen.getByTitle("Switch to 1-0"));
    fireEvent.click(screen.getByTitle("Switch to 0-1"));

    // The selection reset re-selects the newest execution of the restored direction.
    expect(last(mocks.executionCalls)).toBe("exec-new");
  });

  it("keeps the selected execution when the coupling ID changes", () => {
    const props = { chipId: "64Q", metricName: "zx90_gate_fidelity", metricUnit: "%" };
    const { rerender } = render(<CouplingMetricHistoryModal {...props} couplingId="0-1" />);
    fireEvent.click(screen.getByText("#2").closest("button")!);
    expect(last(mocks.executionCalls)).toBe("exec-old");

    rerender(<CouplingMetricHistoryModal {...props} couplingId="1-0" />);

    expect(last(mocks.couplingSeriesCalls)).toBe("1-0");
    expect(last(mocks.executionCalls)).toBe("exec-old");
  });
});

describe("metric history display scale", () => {
  it("multiplies raw values by the configured scale", () => {
    render(
      <QubitMetricHistoryModal
        chipId="64Q"
        qid="3"
        metricName="qubit_anharmonicity"
        metricUnit="MHz"
        metricScale={1000}
      />,
    );

    // The newest execution appears in the list and as the selected metric value.
    expect(screen.getAllByText(/^1000\.0000/)).toHaveLength(2);
    expect(screen.getByText(/^2000\.0000/)).not.toBeNull();
    expect(screen.queryByText(/^1\.0000/)).toBeNull();
  });

  it("keeps raw values when no scale is given for a non-percent unit", () => {
    render(<QubitMetricHistoryModal chipId="64Q" qid="3" metricName="t1" metricUnit="μs" />);

    expect(screen.getAllByText(/^1\.0000/)).toHaveLength(2);
  });

  it.each([
    ["the configured scale", 100],
    ["the percent default", undefined],
  ])("shows a percent metric with %s", (_label, metricScale) => {
    render(
      <CouplingMetricHistoryModal
        chipId="64Q"
        couplingId="0-1"
        metricName="zx90_gate_fidelity"
        metricUnit="%"
        metricScale={metricScale}
      />,
    );

    expect(screen.getAllByText(/^90\.0000/)).toHaveLength(2);
    expect(screen.getByText(/^80\.0000/)).not.toBeNull();
  });
});

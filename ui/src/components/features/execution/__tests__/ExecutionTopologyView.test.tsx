import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { Task } from "@/schemas";

import { ExecutionTopologyView } from "@/components/features/execution/ExecutionTopologyView";
import { buildTaskOccurrences } from "@/components/features/execution/executionTopologyTasks";

function createQueryClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
}

/** Key of the occurrence the filter lists under `label`. */
function occurrenceKey(tasks: Task[], mode: "1q" | "2q", label: string): string {
  const option = buildTaskOccurrences(tasks, mode).options.find(
    (candidate) => candidate.label === label,
  );
  if (!option) throw new Error(`no occurrence labelled ${label}`);
  return option.key;
}

function renderTopologyView(props: React.ComponentProps<typeof ExecutionTopologyView>) {
  const queryClient = createQueryClient();
  return render(
    <QueryClientProvider client={queryClient}>
      <ExecutionTopologyView {...props} />
    </QueryClientProvider>,
  );
}

vi.mock("@/client/chip/chip", () => ({
  useGetChip: () => ({
    data: { data: { size: 4, topology_id: "test-topology" } },
  }),
}));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => ({
    muxSize: 2,
    hasMux: false,
    layoutType: "grid",
    showMuxBoundaries: false,
    qubits: {
      "0": { row: 0, col: 0 },
      "1": { row: 0, col: 1 },
    },
    gridSize: 2,
  }),
}));

vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({
    openMiniChat: vi.fn(),
  }),
  useOptionalChatDock: () => null,
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({
    username: "tester",
  }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    isOwner: false,
  }),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/components/features/execution/DiagnoseTaskWithAi", () => ({
  DiagnoseTaskWithAi: () => null,
}));
// The detail modal's result panels fetch from the API; these tests only check which run opens.
vi.mock("@/components/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: () => null,
}));
vi.mock("@/components/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));
vi.mock("@/components/features/metrics/TaskResultMemo", () => ({ TaskResultMemo: () => null }));

afterEach(() => {
  cleanup();
});

describe("ExecutionTopologyView grid figures", () => {
  it("renders a one-qubit figure without an expand button", () => {
    const tasks: Task[] = [
      {
        task_id: "task-1",
        qid: "0",
        name: "CheckT1",
        status: "completed",
        figure_path: ["/path/to/qubit-figure.png"],
      },
    ];

    renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      executionName: "Execution 1",
      tasks,
      topologyMode: "1q",
      occurrenceKey: occurrenceKey(tasks, "1q", "CheckT1"),
      onToggleFullscreen: vi.fn(),
    });

    expect(screen.getByAltText("Result for QID 0")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Expand figure" })).toBeNull();
  });

  it("renders a coupling figure without an expand button", () => {
    const tasks: Task[] = [
      {
        task_id: "task-2",
        qid: "0-1",
        name: "CheckCoupling",
        status: "completed",
        figure_path: ["/path/to/coupling-figure.png"],
      },
    ];

    renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      executionName: "Execution 1",
      tasks,
      topologyMode: "2q",
      occurrenceKey: occurrenceKey(tasks, "2q", "CheckCoupling"),
      onToggleFullscreen: vi.fn(),
    });

    expect(screen.getByAltText("Result for QID 0-1")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Expand figure" })).toBeNull();
  });
});

describe("ExecutionTopologyView task detail modal", () => {
  it("lists every task of the selected qid regardless of which task name is filtered", () => {
    const tasks: Task[] = [
      { task_id: "task-1", qid: "0", name: "CheckStatus", status: "completed" },
      { task_id: "task-2", qid: "0", name: "CheckRabi", status: "completed" },
      { task_id: "task-3", qid: "0", name: "CreateHPIPulse", status: "completed" },
      { task_id: "task-4", qid: "0", name: "CheckT1", status: "completed" },
    ];

    renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      executionName: "Execution 1",
      tasks,
      topologyMode: "1q",
      occurrenceKey: occurrenceKey(tasks, "1q", "CheckRabi"),
      onToggleFullscreen: vi.fn(),
    });

    fireEvent.click(screen.getByRole("button", { name: "Qubit 0: completed" }));

    expect(screen.getAllByText("CheckStatus").length).toBeGreaterThan(0);
    expect(screen.getAllByText("CheckRabi").length).toBeGreaterThan(0);
    expect(screen.getAllByText("CreateHPIPulse").length).toBeGreaterThan(0);
    expect(screen.getAllByText("CheckT1").length).toBeGreaterThan(0);
    expect(screen.getAllByText("2 / 4").length).toBeGreaterThan(0);
  });
});

describe("ExecutionTopologyView tile status", () => {
  it("names each tile by id and status, and explains it on keyboard focus", () => {
    const tasks: Task[] = [
      { task_id: "task-1", qid: "0", name: "CheckRabi", status: "completed" },
      { task_id: "task-2", qid: "1", name: "CheckRabi", status: "failed" },
    ];

    renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      tasks,
      topologyMode: "1q",
      occurrenceKey: occurrenceKey(tasks, "1q", "CheckRabi"),
      onToggleFullscreen: vi.fn(),
    });

    expect(screen.getByRole("button", { name: "Qubit 0: completed" })).toBeTruthy();
    const failedTile = screen.getByRole("button", { name: "Qubit 1: failed" });

    act(() => failedTile.focus());

    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toBe("Qubit 1: failed");
    expect(failedTile.getAttribute("aria-describedby")).toBe(tooltip.id);
  });
});

describe("ExecutionTopologyView repeated tasks", () => {
  const qubitRuns: Task[] = [
    {
      task_id: "t1-first",
      qid: "0",
      name: "CheckT1",
      status: "failed",
      figure_path: ["/figures/t1-first-q0.png"],
    },
    { task_id: "t1-first-q1", qid: "1", name: "CheckT1", status: "completed" },
    { task_id: "rabi", qid: "0", name: "CheckRabi", status: "completed" },
    {
      task_id: "t1-second",
      qid: "0",
      name: "CheckT1",
      status: "completed",
      figure_path: ["/figures/t1-second-q0.png"],
    },
  ];

  function renderQubitRuns(label: string) {
    return renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      tasks: qubitRuns,
      topologyMode: "1q",
      occurrenceKey: occurrenceKey(qubitRuns, "1q", label),
      onToggleFullscreen: vi.fn(),
    });
  }

  it("draws the figure and status of the selected occurrence only", () => {
    renderQubitRuns("CheckT1 (#1)");
    expect(screen.getByAltText("Result for QID 0").getAttribute("src")).toContain(
      "t1-first-q0.png",
    );
    expect(screen.getByRole("button", { name: "Qubit 0: failed" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Qubit 1: completed" })).toBeTruthy();
    cleanup();

    renderQubitRuns("CheckT1 (#2)");
    expect(screen.getByAltText("Result for QID 0").getAttribute("src")).toContain(
      "t1-second-q0.png",
    );
    expect(screen.getByRole("button", { name: "Qubit 0: completed" })).toBeTruthy();
    // Qubit 1 ran CheckT1 only once, so it has no second occurrence to show.
    expect(screen.queryByRole("button", { name: /^Qubit 1/ })).toBeNull();
  });

  it("opens the detail modal on the selected run among all of the qubit's tasks", () => {
    renderQubitRuns("CheckT1 (#2)");

    fireEvent.click(screen.getByRole("button", { name: "Qubit 0: completed" }));

    expect(screen.getAllByText("3 / 3").length).toBeGreaterThan(0);
    expect(screen.getByText("t1-second")).toBeTruthy();
  });

  it("opens a call-identified occurrence on its own run", () => {
    const runs: Task[] = [
      {
        task_id: "pre",
        qid: "0",
        name: "CheckT1",
        status: "completed",
        invocation: { step_id: "pre_check", call_id: "CheckT1" },
      },
      {
        task_id: "post",
        qid: "0",
        name: "CheckT1",
        status: "failed",
        invocation: { step_id: "post_check", call_id: "CheckT1" },
      },
    ];
    renderTopologyView({
      chipId: "chip-1",
      executionId: "exec-1",
      tasks: runs,
      topologyMode: "1q",
      occurrenceKey: occurrenceKey(runs, "1q", "CheckT1 (post_check)"),
      onToggleFullscreen: vi.fn(),
    });

    fireEvent.click(screen.getByRole("button", { name: "Qubit 0: failed" }));

    expect(screen.getAllByText("2 / 2").length).toBeGreaterThan(0);
    expect(screen.getByText("post")).toBeTruthy();
  });

  it("shows a coupling's occurrence across both directions and opens its run", () => {
    const runs: Task[] = [
      {
        task_id: "cr-0-1-first",
        qid: "0-1",
        name: "CheckCrossResonance",
        status: "completed",
        figure_path: ["/figures/cr-first.png"],
      },
      { task_id: "cr-1-0-first", qid: "1-0", name: "CheckCrossResonance", status: "failed" },
      {
        task_id: "cr-0-1-second",
        qid: "0-1",
        name: "CheckCrossResonance",
        status: "completed",
        figure_path: ["/figures/cr-second.png"],
      },
    ];
    const renderRuns = (label: string) =>
      renderTopologyView({
        chipId: "chip-1",
        executionId: "exec-1",
        tasks: runs,
        topologyMode: "2q",
        occurrenceKey: occurrenceKey(runs, "2q", label),
        onToggleFullscreen: vi.fn(),
      });

    renderRuns("CheckCrossResonance (#1)");
    expect(screen.getByAltText("Result for QID 0-1").getAttribute("src")).toContain("cr-first.png");
    expect(screen.getByRole("button", { name: "Coupling 0-1: failed (2 tasks)" })).toBeTruthy();
    cleanup();

    renderRuns("CheckCrossResonance (#2)");
    expect(screen.getByAltText("Result for QID 0-1").getAttribute("src")).toContain(
      "cr-second.png",
    );
    fireEvent.click(screen.getByRole("button", { name: "Coupling 0-1: completed" }));
    expect(screen.getAllByText("3 / 3").length).toBeGreaterThan(0);
    expect(screen.getByText("cr-0-1-second")).toBeTruthy();
  });
});

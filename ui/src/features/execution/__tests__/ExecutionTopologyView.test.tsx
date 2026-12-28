import type { ComponentProps } from "react";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { Task } from "@/schemas";

import { ExecutionTopologyView } from "@/features/execution/ExecutionTopologyView";
import {
  type TopologyMode,
  buildTaskOccurrences,
} from "@/features/execution/executionTopologyTasks";
import { executionFigureUrl } from "@/lib/utils/executionFiles";
import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  figureImages,
  installCanvasContextStub,
  installFigureImageStub,
  lastCanvasFrame,
  loadAllFigures,
  squareChipTopology,
} from "@/test/chipCanvas";
import { renderWithRouter } from "@/test/router";

const topology = squareChipTopology(4);

vi.mock("@/client/chip/chip", () => ({
  useGetChip: () => ({ data: { data: { size: 16, topology_id: "test-topology" } } }),
}));
vi.mock("@/hooks/useTopologyConfig", () => ({ useTopologyConfig: () => topology }));
vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({ openMiniChat: vi.fn() }),
  useOptionalChatDock: () => null,
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: "tester" }) }));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => ({ isOwner: false }) }));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path }: { path: string }) => <p data-testid="task-figure">{path}</p>,
}));
// The detail modal's result panels fetch from the API; these tests only check which run opens.
vi.mock("@/features/task-results/TaskResultFigure", () => ({ TaskResultFigure: () => null }));
vi.mock("@/features/execution/DiagnoseTaskWithAi", () => ({ DiagnoseTaskWithAi: () => null }));
vi.mock("@/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: () => null,
}));
vi.mock("@/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));
vi.mock("@/features/metrics/TaskResultMemo", () => ({ TaskResultMemo: () => null }));

/** Key of the occurrence the filter lists under `label`. */
function occurrenceKey(tasks: Task[], mode: TopologyMode, label: string): string {
  const option = buildTaskOccurrences(tasks, mode).options.find(
    (candidate) => candidate.label === label,
  );
  if (!option) throw new Error(`no occurrence labelled ${label}`);
  return option.key;
}

function topologyView(
  tasks: Task[],
  topologyMode: TopologyMode,
  label: string | null,
  props: Partial<ComponentProps<typeof ExecutionTopologyView>> = {},
) {
  return (
    <QueryClientProvider client={new QueryClient()}>
      <ExecutionTopologyView
        chipId="chip-1"
        executionId="exec-1"
        executionName="Execution 1"
        tasks={tasks}
        topologyMode={topologyMode}
        occurrenceKey={label === null ? "" : occurrenceKey(tasks, topologyMode, label)}
        {...props}
      />
    </QueryClientProvider>
  );
}

const renderView = (...args: Parameters<typeof topologyView>) =>
  renderWithRouter(topologyView(...args));

const qubitCanvas = () =>
  screen.getByRole("application", { name: "Execution qubit topology canvas" });
const couplingCanvas = () =>
  screen.getByRole("application", { name: "Execution coupling topology canvas" });
const jumpToQubit = (query: string) => canvasJumpTo("Jump to qubit or MUX", query);
const jumpToCoupling = (query: string) => canvasJumpTo("Jump to coupling, qubit, or MUX", query);
const inspector = () => screen.queryByRole("complementary", { name: /inspector/ });
/** What the canvas announces for its selection. */
const announcement = () => document.querySelector("[aria-live='polite'].sr-only")?.textContent;

let restoreCanvas: () => void;
let restoreImages: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
  restoreImages = installFigureImageStub();
});

afterEach(() => {
  cleanup();
  restoreCanvas();
  restoreImages();
});

const qubitRuns: Task[] = [
  {
    task_id: "t1-first",
    qid: "0",
    name: "CheckT1",
    status: "failed",
    message: "fit did not converge",
    figure_path: ["/figures/t1-first-q0.png"],
  },
  { task_id: "t1-first-q1", qid: "1", name: "CheckT1", status: "completed" },
  { task_id: "t1-first-q5", qid: "5", name: "CheckT1", status: "completed" },
  { task_id: "rabi", qid: "0", name: "CheckRabi", status: "completed" },
  {
    task_id: "t1-second",
    qid: "0",
    name: "CheckT1",
    status: "completed",
    figure_path: ["/figures/t1-second-q0.png"],
    output_parameters: { t1: { value: 42, unit: "us" } },
    warnings: [{ code: "low_snr", message: "SNR is low" }],
  },
];

const couplingRuns: Task[] = [
  {
    task_id: "cr-0-1-first",
    qid: "0-1",
    name: "CheckCR",
    status: "completed",
    figure_path: ["/figures/cr-first.png"],
  },
  { task_id: "cr-1-0-first", qid: "1-0", name: "CheckCR", status: "failed", message: "no signal" },
  { task_id: "cr-1-2-first", qid: "1-2", name: "CheckCR", status: "completed" },
  {
    task_id: "cr-0-1-second",
    qid: "0-1",
    name: "CheckCR",
    status: "completed",
    figure_path: ["/figures/cr-second.png"],
  },
];

describe("ExecutionTopologyView qubits", () => {
  it("draws a status tile until the figure of the selected occurrence has loaded", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");

    expect(lastCanvasFrame().images).toHaveLength(0);
    expect(lastCanvasFrame().texts).toEqual(
      expect.arrayContaining(["0", "15", "✕", "failed", "completed", "MUX3"]),
    );
    expect(figureImages()).toHaveLength(1);

    loadAllFigures();

    expect(lastCanvasFrame().images).toEqual([executionFigureUrl("/figures/t1-first-q0.png")]);
    expect(lastCanvasFrame().texts).not.toContain("failed");
  });

  it("draws only the second run of a repeated task when it is selected", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#2)");
    loadAllFigures();

    expect(lastCanvasFrame().images).toEqual([executionFigureUrl("/figures/t1-second-q0.png")]);
    // Qubits 1 and 5 ran CheckT1 once, so only a figure card is left.
    expect(lastCanvasFrame().texts).not.toContain("completed");
  });

  it("inspects the selected run with its warnings and outputs", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#2)");
    jumpToQubit("Q0");

    const panel = inspector()!;
    expect(panel).toHaveAccessibleName("Qubit 0 inspector");
    expect(within(panel).getByText("Q0")).toBeInTheDocument();
    expect(within(panel).getByText("completed")).toBeInTheDocument();
    expect(within(panel).getByText("3 tasks on this qubit")).toBeInTheDocument();
    expect(within(panel).getByTestId("task-figure")).toHaveTextContent("t1-second-q0.png");
    expect(within(panel).getByText("low_snr")).toBeInTheDocument();
    expect(within(panel).getByText("42 us")).toBeInTheDocument();
    expect(announcement()).toBe("Qubit 0: completed · 1 quality warning");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("names a qubit in the hover tooltip and selects it with a click", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");
    jumpToQubit("0");
    fireEvent.keyDown(qubitCanvas(), { key: "Escape" });
    expect(inspector()).toBeNull();

    // The jump centered qubit 0 in the 800x560 fallback viewport.
    const point = { clientX: 400, clientY: 280, pointerId: 1, button: 0 };
    fireEvent.pointerMove(qubitCanvas(), point);
    expect(within(qubitCanvas()).getByText("Qubit 0: failed")).toBeInTheDocument();

    fireEvent.pointerDown(qubitCanvas(), point);
    fireEvent.pointerUp(qubitCanvas(), point);
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");
    expect(within(inspector()!).getByText("fit did not converge")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("steps with the arrow keys between qubits that ran the occurrence", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");

    fireEvent.keyDown(qubitCanvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");
    fireEvent.keyDown(qubitCanvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 1 inspector");
    fireEvent.keyDown(qubitCanvas(), { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Qubit 5 inspector");
    // Qubit 9 below ran nothing.
    fireEvent.keyDown(qubitCanvas(), { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Qubit 5 inspector");
  });

  it("frames a qubit without a task or a MUX without selecting anything", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");

    jumpToQubit("Q1");
    expect(inspector()).not.toBeNull();
    jumpToQubit("Q15");
    expect(screen.queryByRole("status")).toBeNull();
    expect(inspector()).toBeNull();

    jumpToQubit("12");
    jumpToQubit("MUX 3");
    expect(screen.queryByRole("status")).toBeNull();
    expect(inspector()).toBeNull();

    jumpToQubit("Q99");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
  });
});

describe("ExecutionTopologyView couplings", () => {
  it("combines both directions of an occurrence into one coupling", () => {
    renderView(couplingRuns, "2q", "CheckCR (#1)");
    loadAllFigures();

    const { images, texts } = lastCanvasFrame();
    expect(images).toEqual([executionFigureUrl("/figures/cr-first.png")]);
    expect(texts).toEqual(expect.arrayContaining(["0-1", "1-2", "✕"]));
    // Qubit 2 in the backdrop, and the count of coupling 0-1.
    expect(texts.filter((text) => text === "2")).toHaveLength(2);

    jumpToCoupling("1-0");
    expect(announcement()).toBe("Coupling 0-1: failed (2 tasks)");
    const panel = inspector()!;
    expect(panel).toHaveAccessibleName("Coupling 0-1 inspector");
    expect(within(panel).getByText("2 tasks")).toBeInTheDocument();
    expect(within(panel).getByText("3 tasks on this coupling")).toBeInTheDocument();
    expect(within(panel).getByTestId("task-figure")).toHaveTextContent("cr-first.png");
    expect(within(panel).getByText("no signal")).toBeInTheDocument();
  });

  it("jumps to couplings, qubits, and MUXes and steps between couplings", () => {
    renderView(couplingRuns, "2q", "CheckCR (#1)");

    jumpToCoupling("0-1");
    fireEvent.keyDown(couplingCanvas(), { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Coupling 1-2 inspector");

    jumpToCoupling("Q12");
    expect(screen.queryByRole("status")).toBeNull();
    expect(inspector()).toBeNull();
    jumpToCoupling("MUX 3");
    expect(screen.queryByRole("status")).toBeNull();
    // 2-3 is on the chip but ran nothing.
    jumpToCoupling("2-3");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
  });

  it("opens the second run of a coupling among all its tasks", () => {
    renderView(couplingRuns, "2q", "CheckCR (#2)");
    loadAllFigures();
    expect(lastCanvasFrame().images).toEqual([executionFigureUrl("/figures/cr-second.png")]);

    jumpToCoupling("0-1");
    expect(announcement()).toBe("Coupling 0-1: completed");
    fireEvent.click(screen.getByRole("button", { name: "All Tasks (3)" }));

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getAllByText("3 / 3").length).toBeGreaterThan(0);
    expect(within(dialog).getByText("cr-0-1-second")).toBeInTheDocument();
  });
});

describe("ExecutionTopologyView task details", () => {
  it("lists every task of the qubit, starting at the selected run", () => {
    renderView(qubitRuns, "1q", "CheckRabi");
    jumpToQubit("0");
    fireEvent.click(screen.getByRole("button", { name: "All Tasks (3)" }));

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getAllByText("CheckT1").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("CheckRabi").length).toBeGreaterThan(0);
    expect(within(dialog).getAllByText("2 / 3").length).toBeGreaterThan(0);

    fireEvent.click(within(dialog).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");
  });

  it.each(["Enter", " "])("opens with the %j key on a call-identified occurrence", (key) => {
    const runs: Task[] = ["pre_check", "post_check"].map((step) => ({
      task_id: `${step}-run`,
      qid: "0",
      name: "CheckT1",
      status: "completed",
      invocation: { step_id: step, call_id: "CheckT1" },
    }));
    renderView(runs, "1q", "CheckT1 (post_check)");

    fireEvent.keyDown(qubitCanvas(), { key });
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.keyDown(qubitCanvas(), { key: "ArrowRight" });
    fireEvent.keyDown(qubitCanvas(), { key });

    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getAllByText("2 / 2").length).toBeGreaterThan(0);
    expect(within(dialog).getByText("post_check-run")).toBeInTheDocument();
  });

  it("returns focus to the canvas so the arrow keys keep stepping", async () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");
    qubitCanvas().focus();
    fireEvent.keyDown(qubitCanvas(), { key: "ArrowRight" });
    fireEvent.keyDown(qubitCanvas(), { key: "Enter" });

    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(qubitCanvas()).toHaveFocus());
  });

  it("offers a single task's details by name", () => {
    renderView(qubitRuns, "1q", "CheckT1 (#1)");
    jumpToQubit("1");
    expect(screen.getByRole("button", { name: "Task Details" })).toBeInTheDocument();
    expect(within(inspector()!).getByText("No figure for this result")).toBeInTheDocument();
  });
});

describe("ExecutionTopologyView view changes", () => {
  const tasks = [...qubitRuns, ...couplingRuns];

  it("clears the selection when the occurrence or the mode changes, and does not restore it", () => {
    const { rerender } = renderWithRouter(topologyView(tasks, "1q", "CheckT1 (#1)"));
    jumpToQubit("0");
    expect(inspector()).not.toBeNull();

    // Qubit 0 also ran the second occurrence, but the selection was made on the first.
    rerender(topologyView(tasks, "1q", "CheckT1 (#2)"));
    expect(inspector()).toBeNull();
    rerender(topologyView(tasks, "1q", "CheckT1 (#1)"));
    expect(inspector()).toBeNull();

    jumpToQubit("0");
    rerender(topologyView(tasks, "2q", "CheckCR (#1)"));
    expect(inspector()).toBeNull();
    expect(couplingCanvas()).toBeInTheDocument();
  });

  it.each([
    ["others remain", (task: Task) => task.qid !== "0"],
    ["no task remains", () => false],
  ])("does not reopen a refreshed-away entity when it returns (%s)", (_, keep) => {
    // A key from the full task list, so the view stays on one occurrence throughout.
    const props = { occurrenceKey: occurrenceKey(tasks, "1q", "CheckT1 (#1)") };
    const { rerender } = renderWithRouter(topologyView(tasks, "1q", null, props));
    jumpToQubit("0");
    fireEvent.click(screen.getByRole("button", { name: "All Tasks (3)" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    rerender(topologyView(tasks.filter(keep), "1q", null, props));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toBeNull();

    rerender(topologyView(tasks, "1q", null, props));
    expect(qubitCanvas()).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toBeNull();
  });

  it("does not carry a selection over to another execution", () => {
    const { rerender } = renderWithRouter(topologyView(tasks, "1q", "CheckT1 (#1)"));
    jumpToQubit("0");
    fireEvent.keyDown(qubitCanvas(), { key: "Enter" });
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    rerender(topologyView(tasks, "1q", "CheckT1 (#1)", { executionId: "exec-2" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toBeNull();
  });

  it("keeps the selection while a running execution refreshes its tasks", () => {
    const { rerender } = renderWithRouter(topologyView(tasks, "1q", "CheckT1 (#1)"));
    jumpToQubit("1");

    const refreshed = tasks.map((task) =>
      task.task_id === "t1-first-q1" ? { ...task, status: "failed" } : { ...task },
    );
    rerender(topologyView(refreshed, "1q", "CheckT1 (#1)"));
    expect(within(inspector()!).getByText("failed")).toBeInTheDocument();
  });

  it("explains an occurrence without tasks for the mode", () => {
    renderView([], "1q", null);
    expect(screen.getByText("No one-qubit tasks to display in topology view")).toBeInTheDocument();
    expect(screen.queryByRole("application")).toBeNull();
    cleanup();

    renderView(qubitRuns, "2q", null);
    expect(screen.getByText("No coupling tasks to display in topology view")).toBeInTheDocument();
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderView(qubitRuns, "1q", "CheckT1 (#2)");
    jumpToQubit("0");
    loadAllFigures();
    expect(inspector()).not.toBeNull();
    await expectNoA11yViolations();
    cleanup();

    renderView(couplingRuns, "2q", "CheckCR (#1)");
    jumpToCoupling("0-1");
    expect(inspector()).not.toBeNull();
    await expectNoA11yViolations();
  });
});

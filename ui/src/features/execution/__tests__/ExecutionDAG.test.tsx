import type { ComponentType, ReactNode } from "react";

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import dagre from "dagre";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionDAG } from "@/features/execution/ExecutionDAG";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";
import { filterTaskResults } from "@/lib/demo/demoTaskResults";
import type { ListTaskResultsParams, TaskResultListItem } from "@/schemas";

import { type TaskFixture, graphOf } from "./executionGraphFixture";

const mocks = vi.hoisted(() => ({
  capturedProps: null as Record<string, unknown> | null,
  capturedControlsProps: null as Record<string, unknown> | null,
  fitView: vi.fn(),
  /** What the API holds: the list and the full execution are answered from these. */
  tasks: [] as unknown[],
  listRequests: [] as Record<string, unknown>[],
  /** Whether each request for the full execution was enabled, by its parameters. */
  executionRequests: [] as unknown[],
  isExecutionLoading: false,
}));

vi.mock("@xyflow/react", () => {
  type FakeNode = {
    id: string;
    data: Record<string, unknown>;
    position: { x: number; y: number };
  };
  type FakeReactFlowProps = {
    nodes?: FakeNode[];
    children?: ReactNode;
    onNodeClick?: (event: unknown, node: FakeNode) => void;
    [key: string]: unknown;
  };
  return {
    ReactFlow: (props: FakeReactFlowProps) => {
      mocks.capturedProps = props;
      return (
        <div data-testid="react-flow">
          {props.nodes?.map((node) => (
            <button
              key={node.id}
              type="button"
              data-testid={`node-${node.id}`}
              onClick={(event) => props.onNodeClick?.(event, node)}
            >
              {node.id}
            </button>
          ))}
          {props.children}
        </div>
      );
    },
    Background: () => null,
    Controls: (props: { children?: ReactNode; [key: string]: unknown }) => {
      mocks.capturedControlsProps = props;
      return <div data-testid="controls">{props.children}</div>;
    },
    ControlButton: ({ children, ...props }: { children?: ReactNode; [key: string]: unknown }) => (
      <button type="button" {...props}>
        {children}
      </button>
    ),
    Handle: () => null,
    Position: { Left: "left", Right: "right" },
    ReactFlowProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
    Panel: ({ children }: { children: ReactNode }) => <div>{children}</div>,
    MarkerType: { ArrowClosed: "arrowclosed" },
    useReactFlow: () => ({ fitView: mocks.fitView }),
  };
});

vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: () => <div>TaskFigure</div>,
}));

const results: Record<string, Record<string, unknown>> = {
  "task-1": {
    task_id: "task-1",
    task_name: "CheckT1",
    status: "completed",
    qid: "0",
    chip_id: "64Q",
    execution_id: "20261031-003",
    output_parameters: { t1: { value: 12.3, unit: "us" } },
  },
  "task-2": {
    task_id: "task-2",
    task_name: "CheckT2",
    status: "running",
    qid: "0",
    chip_id: "64Q",
    execution_id: "20261031-003",
  },
  "t-257": {
    task_id: "t-257",
    task_name: "CheckT1",
    status: "failed",
    qid: "1",
    chip_id: "1024Q",
    execution_id: "20261230-001",
  },
};

vi.mock("@/features/provenance/TaskLineageSection", () => ({
  TaskLineageSection: () => null,
}));

vi.mock("@/client/task-result/task-result", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task-result/task-result")>()),
  useListTaskResults: (params: ListTaskResultsParams) => {
    mocks.listRequests.push(params);
    return { data: { data: answerList(params) }, isLoading: false, isError: false };
  },
}));

vi.mock("@/client/execution/execution", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/execution/execution")>()),
  useGetExecution: (_id: string, params: unknown, options: { query: { enabled?: boolean } }) => {
    if (!options.query.enabled) return { data: undefined, isLoading: false, isError: false };
    mocks.executionRequests.push(params);
    const task = (mocks.tasks as TaskFixture[]).map((item) => ({ ...item, name: item.task_name }));
    return mocks.isExecutionLoading
      ? { data: undefined, isLoading: true, isError: false }
      : { data: { data: { task } }, isLoading: false, isError: false };
  },
}));

vi.mock("@/client/task/task", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task/task")>()),
  useGetTaskResult: (taskId: string) => ({
    data: taskId ? { data: results[taskId] } : undefined,
    isLoading: false,
    isError: false,
  }),
}));

// Journey recording has its own tests; it needs the auth and project providers.
vi.mock("@/features/first-calibration/useRecordJourneyResultView", () => ({
  useRecordJourneyResultView: () => {},
}));

vi.mock("@/client/task-file/task-file", () => ({
  useGetTaskFileSettings: () => ({ data: undefined }),
  useListTaskInfo: () => ({ data: undefined }),
}));

/** The list API's answer over `mocks.tasks`, filtered, counted and paged as the server does. */
function answerList(params: ListTaskResultsParams) {
  const items = (mocks.tasks as TaskFixture[]).map((task): TaskResultListItem => ({
    qid: "",
    status: "completed",
    chip_id: "64Q",
    execution_id: "exec-1",
    ...task,
  }));
  const query = new URLSearchParams(
    Object.entries(params).flatMap(([name, value]) =>
      // The fixtures are listed oldest first already.
      value == null || name === "sort_order" ? [] : [[name, String(value)]],
    ),
  );
  return filterTaskResults(
    { items, total: items.length, skip: 0, limit: items.length, status_counts: {} },
    query,
  );
}

const tasks: TaskFixture[] = [
  { task_id: "task-1", task_name: "CheckT1", status: "completed" },
  { task_id: "task-2", task_name: "CheckT2", status: "running", upstream_id: "task-1" },
  { task_id: "task-3", task_name: "CheckT2", status: "completed" },
];

function dag(fixtures: readonly TaskFixture[], pollInterval: number | false = false) {
  mocks.tasks = [...fixtures];
  return <ExecutionDAG graph={graphOf(fixtures)} pollInterval={pollInterval} />;
}

const renderDag = (fixtures: readonly TaskFixture[]) => renderWithRouter(dag(fixtures));

/** The graph with one node per task, whose click opens the task's result. */
function renderIndividual() {
  const view = renderDag(tasks);
  fireEvent.click(screen.getByRole("button", { name: /Individual/ }));
  return view;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  mocks.capturedProps = null;
  mocks.capturedControlsProps = null;
  mocks.fitView.mockClear();
  mocks.tasks = [];
  mocks.listRequests = [];
  mocks.executionRequests = [];
  mocks.isExecutionLoading = false;
});

describe("ExecutionDAG lock control", () => {
  it("starts unlocked with pan/zoom enabled and node dragging disabled", () => {
    renderIndividual();

    expect(screen.getByRole("button", { name: "Lock view" })).toBeTruthy();
    expect(mocks.capturedProps).toMatchObject({
      zoomOnScroll: true,
      panOnScroll: false,
      panOnDrag: true,
      zoomOnPinch: true,
      zoomOnDoubleClick: true,
      preventScrolling: true,
      nodesDraggable: false,
      nodesConnectable: false,
      elementsSelectable: false,
    });
    expect(mocks.capturedControlsProps).toMatchObject({
      showInteractive: false,
      showZoom: true,
      showFitView: true,
      fitViewOptions: { padding: 0.05, minZoom: 0.1, maxZoom: 1.5 },
    });
    expect(screen.getByTitle("Fit to view")).toBeTruthy();
  });

  it("locks pan/zoom on the first click of the lock control", () => {
    renderIndividual();
    mocks.fitView.mockClear();

    fireEvent.click(screen.getByRole("button", { name: "Lock view" }));

    expect(mocks.fitView).toHaveBeenCalledWith({
      padding: 0.05,
      minZoom: 0.1,
      maxZoom: 1.5,
      duration: 0,
    });
    expect(mocks.capturedProps).toMatchObject({
      zoomOnScroll: false,
      panOnScroll: false,
      panOnDrag: false,
      zoomOnPinch: false,
      zoomOnDoubleClick: false,
      preventScrolling: false,
      nodesDraggable: false,
      nodesConnectable: false,
      elementsSelectable: false,
    });
    expect(mocks.capturedControlsProps).toMatchObject({
      showInteractive: false,
      showZoom: false,
      showFitView: false,
    });
    expect(screen.queryByTitle("Fit to view")).toBeNull();
    expect(screen.getByRole("button", { name: "Unlock view" })).toHaveAttribute(
      "title",
      "Unlock view",
    );
  });

  it("restores pan/zoom and the Controls buttons on the second click", () => {
    renderIndividual();

    fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
    expect(mocks.capturedControlsProps).toMatchObject({ showZoom: false, showFitView: false });
    mocks.fitView.mockClear();

    fireEvent.click(screen.getByRole("button", { name: "Unlock view" }));

    expect(mocks.fitView).not.toHaveBeenCalled();
    expect(mocks.capturedControlsProps).toMatchObject({
      showInteractive: false,
      showZoom: true,
      showFitView: true,
    });
    expect(screen.getByTitle("Fit to view")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Lock view" })).toBeTruthy();
    expect(mocks.capturedProps).toMatchObject({
      zoomOnScroll: true,
      panOnDrag: true,
      nodesDraggable: false,
      elementsSelectable: false,
    });
  });
});

describe("ExecutionDAG fullscreen", () => {
  it("toggles the fullscreen overlay and exits on Escape", () => {
    const { container } = renderIndividual();

    const toggle = screen.getByRole("button", { name: "Fullscreen" });
    expect(container.firstChild).not.toHaveClass("fixed");

    fireEvent.click(toggle);

    expect(container.firstChild).toHaveClass("fixed");
    expect(container.firstChild).toHaveClass("inset-0");
    expect(screen.getByRole("button", { name: "Exit fullscreen" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    fireEvent.keyDown(window, { key: "Escape" });

    expect(container.firstChild).not.toHaveClass("fixed");
  });

  it("fits on mount but keeps the user's viewport when fullscreen toggles unlocked", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      act(() => {
        vi.runAllTimers();
      });
      expect(mocks.fitView).toHaveBeenCalledWith(expect.objectContaining({ duration: 0 }));
      mocks.fitView.mockClear();

      fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("re-fits the locked graph when fullscreen toggles", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
      act(() => {
        vi.runAllTimers();
      });
      mocks.fitView.mockClear();

      fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).toHaveBeenCalledWith(expect.objectContaining({ duration: 0 }));
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("ExecutionDAG node interaction", () => {
  it("opens the shared task result preview for the clicked node", () => {
    renderIndividual();

    const preview = screen.getByRole("complementary", { hidden: true });
    expect(preview).toHaveAttribute("aria-hidden", "true");
    expect(screen.queryByText("CheckT1")).toBeNull();

    fireEvent.click(screen.getByTestId("node-task-1"));

    expect(preview).toHaveAttribute("aria-hidden", "false");
    expect(screen.getByRole("heading", { name: "CheckT1" })).toBeTruthy();
    expect(screen.getByText("completed")).toBeTruthy();
    expect(screen.getByText("12.3 us")).toBeTruthy();
    expect(screen.getByRole("link", { name: /Open full page/ })).toHaveAttribute(
      "href",
      "/task-results/task-1",
    );
    // The preview already sits on the execution page.
    expect(screen.queryByRole("link", { name: /^Execution$/ })).toBeNull();
  });

  it("keeps the user's viewport when the preview opens on the unlocked canvas", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      const canvas = screen.getByTestId("execution-flow-canvas");
      act(() => {
        vi.runAllTimers();
      });
      mocks.fitView.mockClear();

      fireEvent.click(screen.getByTestId("node-task-1"));
      expect(canvas).toHaveClass("lg:mr-[calc(40vw-2.5rem)]");
      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("gives the canvas up to the preview and re-fits the locked graph afterwards", async () => {
    renderIndividual();
    fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
    const canvas = screen.getByTestId("execution-flow-canvas");
    expect(canvas).not.toHaveClass("lg:mr-[calc(40vw-2.5rem)]");
    const fitCallsBefore = mocks.fitView.mock.calls.length;

    fireEvent.click(screen.getByTestId("node-task-1"));

    expect(canvas).toHaveClass("lg:mr-[calc(40vw-2.5rem)]");
    await waitFor(() =>
      expect(mocks.fitView).toHaveBeenCalledWith(expect.objectContaining({ duration: 300 })),
    );
    expect(mocks.fitView.mock.calls.length).toBeGreaterThan(fitCallsBefore);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(canvas).not.toHaveClass("lg:mr-[calc(40vw-2.5rem)]");
  });

  it("cancels the pending preview fit when the canvas is unlocked before it runs", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
      act(() => {
        vi.runAllTimers();
      });
      mocks.fitView.mockClear();

      fireEvent.click(screen.getByTestId("node-task-1"));
      fireEvent.click(screen.getByRole("button", { name: "Unlock view" }));
      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("fits the final width when the canvas is locked during the preview transition", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      act(() => {
        vi.runAllTimers();
      });
      mocks.fitView.mockClear();

      fireEvent.click(screen.getByTestId("node-task-1"));
      act(() => {
        vi.advanceTimersByTime(100);
      });
      fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
      // The lock button fits the intermediate width at once.
      expect(mocks.fitView).toHaveBeenCalledTimes(1);
      expect(mocks.fitView).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 0 }));

      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).toHaveBeenCalledTimes(2);
      expect(mocks.fitView).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 300 }));
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not re-fit when the canvas is locked after the preview transition", () => {
    vi.useFakeTimers();
    try {
      renderIndividual();
      act(() => {
        vi.runAllTimers();
      });

      fireEvent.click(screen.getByTestId("node-task-1"));
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      mocks.fitView.mockClear();
      fireEvent.click(screen.getByRole("button", { name: "Lock view" }));
      act(() => {
        vi.runAllTimers();
      });

      expect(mocks.fitView).toHaveBeenCalledTimes(1);
      expect(mocks.fitView).toHaveBeenLastCalledWith(expect.objectContaining({ duration: 0 }));
    } finally {
      vi.useRealTimers();
    }
  });

  it("lets Escape close the preview before it exits fullscreen", () => {
    const { container } = renderIndividual();

    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    fireEvent.click(screen.getByTestId("node-task-1"));
    const canvas = screen.getByTestId("execution-flow-canvas");
    expect(container.firstChild).toHaveClass("fixed");
    expect(canvas).toHaveClass("lg:mr-[calc(40vw-1rem)]");

    fireEvent.keyDown(window, { key: "Escape" });

    expect(screen.queryByText("CheckT1")).toBeNull();
    expect(container.firstChild).toHaveClass("fixed");

    fireEvent.keyDown(window, { key: "Escape" });

    expect(container.firstChild).not.toHaveClass("fixed");
  });

  it("marks the selected node and closes the preview on Escape", () => {
    renderIndividual();

    fireEvent.click(screen.getByTestId("node-task-2"));

    const nodes = mocks.capturedProps?.nodes as Array<{
      id: string;
      data: { isSelected: boolean };
    }>;
    expect(nodes.find((node) => node.id === "task-2")?.data.isSelected).toBe(true);
    expect(nodes.find((node) => node.id === "task-1")?.data.isSelected).toBe(false);
    expect(screen.getByRole("heading", { name: "CheckT2" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });

    expect(screen.getByRole("complementary", { hidden: true })).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    expect(screen.queryByText("CheckT2")).toBeNull();
    const nodesAfterClose = mocks.capturedProps?.nodes as Array<{ data: { isSelected: boolean } }>;
    expect(nodesAfterClose.every((node) => !node.data.isSelected)).toBe(true);
  });
});

describe("ExecutionDAG theme", () => {
  it("colors nodes with semantic status classes and draws static theme-colored edges", () => {
    renderIndividual();

    const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
      string,
      (props: { data: Record<string, unknown> }) => ReactNode
    >;
    const CustomNode = nodeTypes.custom;
    const { container } = render(
      <>{CustomNode({ data: { name: "CheckT1", status: "failed", isSelected: false } })}</>,
    );
    const node = container.firstElementChild as HTMLElement;
    expect(node.className).toContain("border-error");
    expect(node.className).toContain("text-error");
    expect(node.getAttribute("style")).toBeNull();

    const edges = mocks.capturedProps?.edges as { animated?: boolean; style: { stroke: string } }[];
    expect(edges).toHaveLength(1);
    expect(edges[0].animated).toBeFalsy();
    expect(edges[0].style.stroke).toContain("--color-base-content");
    const defaults = mocks.capturedProps?.defaultEdgeOptions as { animated?: boolean };
    expect(defaults.animated).toBeFalsy();
  });
});

const last = <T,>(values: readonly T[]) => values[values.length - 1];

const TASK_TYPES = ["CheckRabi", "CheckT1", "CheckT2", "CheckRamsey"];

/**
 * One run of each task type per qubit, each run downstream of the previous type on the same
 * qubit. The first three qubits fail every task, and qubit 0 warns on CheckT1.
 */
function qubitTasks(qubits: number, withInvocation = true): TaskFixture[] {
  return TASK_TYPES.flatMap((type, typeIndex) =>
    Array.from({ length: qubits }, (_, qid): TaskFixture => {
      const index = typeIndex * qubits + qid;
      return {
        task_id: `t-${index}`,
        task_name: type,
        qid: String(qid),
        status: qid < 3 ? "failed" : "completed",
        upstream_id: typeIndex > 0 ? `t-${index - qubits}` : undefined,
        warnings:
          type === "CheckT1" && qid === 0 ? [{ code: "weak_peak", message: "Weak peak" }] : [],
        invocation: withInvocation ? { step_id: "calibrate", call_id: type } : undefined,
      };
    }),
  );
}

const withStatus = (
  fixtures: readonly TaskFixture[],
  from: string,
  to: string,
  taskName = "CheckT1",
) =>
  fixtures.map((task) =>
    task.task_name === taskName && task.status === from ? { ...task, status: to } : task,
  );

type CapturedNode = {
  id: string;
  type?: string;
  position: { x: number; y: number };
  data: {
    isSelected: boolean;
    node: Record<string, unknown>;
    onShowFailed: (nodeId: string) => void;
  };
};

function renderedNodes(): CapturedNode[] {
  return (mocks.capturedProps?.nodes ?? []) as CapturedNode[];
}

function groupNode(taskName: string): CapturedNode {
  const node = renderedNodes().find((candidate) => candidate.data.node.task_name === taskName);
  if (!node) throw new Error(`No group node ${taskName}`);
  return node;
}

const openGroup = (taskName: string) =>
  fireEvent.click(screen.getByTestId(`node-${groupNode(taskName).id}`));

const groupPanel = (taskName = "CheckT1") => screen.getByRole("region", { name: taskName });
const queryGroupPanel = () => screen.queryByTestId("execution-group-panel");
const preview = () => screen.getByRole("complementary", { hidden: true });

/** The mocked canvas draws plain buttons; this draws the real node beside it. */
function renderGroupNode(taskName: string) {
  const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
    string,
    ComponentType<{ data: CapturedNode["data"] }>
  >;
  const GroupNode = nodeTypes.taskGroup;
  return render(<GroupNode data={groupNode(taskName).data} />).container;
}

describe("ExecutionDAG grouped view", () => {
  it("draws one node per planned call without reading the full execution", () => {
    renderDag(qubitTasks(256));

    expect(renderedNodes().map((node) => [node.type, node.data.node.task_name])).toEqual(
      TASK_TYPES.map((type) => ["taskGroup", type]),
    );
    expect(groupNode("CheckT1").id).toBe('["call","calibrate","CheckT1"]');
    expect(mocks.capturedProps?.edges).toHaveLength(3);
    expect(screen.getByRole("button", { name: /Grouped/ })).toHaveAttribute("aria-pressed", "true");
    // 1,024 tasks are past the individual view's layout cap.
    expect(screen.getByRole("button", { name: /Individual/ })).toBeDisabled();
    expect(screen.getByText("Individual view shows up to 300 tasks")).toBeTruthy();
    expect(screen.getByText("Select a group to list its tasks")).toBeTruthy();
    expect(mocks.executionRequests).toEqual([]);
    expect(mocks.listRequests).toEqual([]);
  });

  it("draws a node with its call, status, counts, and duration", () => {
    const fixtures = qubitTasks(256).map((task) =>
      task.task_name === "CheckT1"
        ? {
            ...task,
            status: { "3": "skipped", "4": "cancelled", "5": "running" }[task.qid!] ?? task.status,
            invocation: { step_id: "calibrate", call_id: "t1_fine" },
          }
        : task,
    );
    const graph = graphOf(fixtures);
    graph.nodes[1].elapsed_time = "0:05:00";
    renderWithRouter(<ExecutionDAG graph={graph} pollInterval={false} />);

    const container = renderGroupNode("CheckT1");

    expect((container.firstElementChild as HTMLElement).className).toContain("border-info");
    expect(within(container).getByRole("button", { name: /^CheckT1/ })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(container).toHaveTextContent("calibrate · t1_fine");
    expect(container).toHaveTextContent("250/256 completed · 256 targets");
    expect(container).toHaveTextContent("1 running");
    expect(container).toHaveTextContent("3 failed");
    expect(container).toHaveTextContent("1 skipped");
    expect(container).toHaveTextContent("1 cancelled");
    expect(container).toHaveTextContent("1 quality warning");
    expect(container).toHaveTextContent("Elapsed 0:05:00");
  });

  it("says when there is nothing to draw yet", () => {
    const { rerender } = renderWithRouter(dag([], 5000));
    expect(screen.getByText("Waiting for the first task")).toBeTruthy();
    expect(screen.queryByTestId("react-flow")).toBeNull();

    rerender(dag([]));
    expect(screen.getByText("No tasks were recorded")).toBeTruthy();
  });

  it("offers no view toggle when every node is one task", () => {
    renderDag(qubitTasks(1));

    expect(screen.queryByRole("group", { name: "Graph view" })).toBeNull();
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
  });

  it("groups by task name when tasks carry no invocation", () => {
    renderDag(qubitTasks(30, false));

    expect(renderedNodes().map((node) => node.id)).toEqual(
      TASK_TYPES.map((type) => JSON.stringify(["task", null, type])),
    );
  });
});

describe("ExecutionDAG layout across polls", () => {
  const positions = () => new Map(renderedNodes().map((node) => [node.id, node.position]));

  it("keeps every node in place and lays nothing out again when only statuses change", () => {
    const layout = vi.spyOn(dagre, "layout");
    const fixtures = withStatus(qubitTasks(256), "completed", "running");
    const { rerender } = renderWithRouter(dag(fixtures, 5000));
    openGroup("CheckT1");
    const before = positions();
    const layouts = layout.mock.calls.length;
    expect(layouts).toBeGreaterThan(0);
    expect(groupNode("CheckT1").data.node).toMatchObject({ running: 253, completed: 0 });
    mocks.fitView.mockClear();

    // The next poll: more tasks completed, and the server lists the nodes in another order.
    const graph = graphOf(qubitTasks(256));
    graph.nodes.reverse();
    graph.edges.reverse();
    rerender(<ExecutionDAG graph={graph} pollInterval={5000} />);

    expect(groupNode("CheckT1").data.node).toMatchObject({ running: 0, completed: 253 });
    expect(layout).toHaveBeenCalledTimes(layouts);
    expect(positions()).toEqual(before);
    expect(mocks.fitView).not.toHaveBeenCalled();
    expect(groupPanel()).toBeTruthy();
  });

  it("lays the graph out again when a node arrives", () => {
    const layout = vi.spyOn(dagre, "layout");
    const all = qubitTasks(4);
    const { rerender } = renderWithRouter(dag(all.slice(0, 12), 5000));
    const layouts = layout.mock.calls.length;

    rerender(dag(all, 5000));

    expect(renderedNodes()).toHaveLength(4);
    expect(layout).toHaveBeenCalledTimes(layouts + 1);
  });
});

describe("ExecutionDAG focus running", () => {
  it("centers the running nodes, and is offered only while there are any", () => {
    const { rerender } = renderWithRouter(
      dag(withStatus(qubitTasks(8), "completed", "running"), 5000),
    );
    mocks.fitView.mockClear();

    fireEvent.click(screen.getByRole("button", { name: "Focus running" }));

    expect(mocks.fitView).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ nodes: [{ id: groupNode("CheckT1").id }], maxZoom: 1 }),
    );

    rerender(dag(qubitTasks(8), 5000));
    expect(screen.queryByRole("button", { name: "Focus running" })).toBeNull();
  });

  it("is disabled on a locked canvas", () => {
    renderDag(withStatus(qubitTasks(8), "completed", "running"));

    fireEvent.click(screen.getByRole("button", { name: "Lock view" }));

    expect(screen.getByRole("button", { name: "Focus running" })).toBeDisabled();
  });
});

describe("ExecutionDAG task list", () => {
  it("requests one page of the opened call, filters on the server, and previews a task", () => {
    renderDag(qubitTasks(256));
    openGroup("CheckT1");

    const panel = groupPanel();
    const list = within(panel).getByRole("list", { name: "CheckT1 tasks" });
    expect(last(mocks.listRequests)).toEqual({
      execution_id: "exec-1",
      graph_node_id: '["call","calibrate","CheckT1"]',
      sort_order: "asc",
      status: undefined,
      skip: 0,
      limit: 50,
    });
    expect(within(list).getAllByRole("button")).toHaveLength(50);
    expect(within(list).getAllByRole("button")[0]).toHaveTextContent("0-CheckT1");
    expect(within(panel).getByText("1–50 of 256")).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(groupNode("CheckT1").data.isSelected).toBe(true);

    fireEvent.click(within(panel).getByRole("button", { name: "Next page" }));
    expect(last(mocks.listRequests)).toMatchObject({ skip: 50, limit: 50 });
    expect(within(panel).getByText("51–100 of 256")).toBeTruthy();
    expect(within(list).getAllByRole("button")[0]).toHaveTextContent("50-CheckT1");

    fireEvent.click(within(panel).getByRole("radio", { name: "failed (3)" }));
    expect(last(mocks.listRequests)).toMatchObject({ status: "failed", skip: 0 });
    expect(within(panel).getByText("1–3 of 3")).toBeTruthy();
    expect(within(list).getAllByRole("button")).toHaveLength(3);
    expect(within(panel).getByRole("button", { name: "Next page" })).toBeDisabled();

    fireEvent.click(within(list).getByRole("button", { name: /^1-CheckT1/ }));

    expect(preview()).toHaveAttribute("aria-hidden", "false");
    expect(screen.getByRole("heading", { level: 2, name: "CheckT1" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: /^1-CheckT1/ })).toHaveAttribute(
      "aria-current",
      "true",
    );

    fireEvent.click(within(panel).getByRole("radio", { name: "All statuses" }));
    expect(within(panel).getByText("1–50 of 256")).toBeTruthy();
  });

  it("opens on the failed tasks from a node's failed count, even over an open list", () => {
    renderDag(qubitTasks(256));
    const failedCount = within(renderGroupNode("CheckT1")).getByRole("button", {
      name: "3 failed, list them",
    });

    fireEvent.click(failedCount);
    const failed = () => within(groupPanel()).getByRole("radio", { name: "failed (3)" });
    expect(failed()).toBeChecked();
    expect(within(groupPanel()).getByText("1–3 of 3")).toBeTruthy();

    fireEvent.click(within(groupPanel()).getByRole("radio", { name: "All statuses" }));
    expect(failed()).not.toBeChecked();
    fireEvent.click(failedCount);
    expect(failed()).toBeChecked();

    // The node itself lists every task.
    openGroup("CheckT1");
    expect(within(groupPanel()).getByText("1–50 of 256")).toBeTruthy();
  });

  it("closes the preview, then the task list, on successive Escapes", () => {
    renderDag(qubitTasks(256));
    openGroup("CheckT1");
    fireEvent.click(within(groupPanel()).getByRole("button", { name: /^1-CheckT1/ }));

    fireEvent.keyDown(window, { key: "Escape" });
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(queryGroupPanel()).not.toBeNull();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(queryGroupPanel()).toBeNull();
  });

  it("shows every task again when the filtered status no longer has any after a refresh", () => {
    const { rerender } = renderWithRouter(
      dag(withStatus(qubitTasks(256), "completed", "running"), 5000),
    );
    openGroup("CheckT1");
    fireEvent.click(within(groupPanel()).getByRole("radio", { name: "running (253)" }));
    fireEvent.click(within(groupPanel()).getByRole("button", { name: "Next page" }));
    expect(within(groupPanel()).getByText("51–100 of 253")).toBeTruthy();

    // Every running task completes in the next poll.
    rerender(dag(qubitTasks(256), 5000));

    expect(within(groupPanel()).queryByRole("radio", { name: /^running/ })).toBeNull();
    expect(within(groupPanel()).getByText("1–50 of 256")).toBeTruthy();
    for (const radio of within(groupPanel()).getAllByRole("radio")) {
      expect(radio).not.toBeChecked();
    }
  });

  it("closes the preview, the task list, then fullscreen, even when the list opened first", () => {
    renderDag(qubitTasks(256));
    openGroup("CheckT1");
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    fireEvent.click(within(groupPanel()).getByRole("button", { name: /^1-CheckT1/ }));
    const isFullscreen = () => screen.queryByRole("button", { name: "Exit fullscreen" }) !== null;

    fireEvent.keyDown(window, { key: "Escape" });
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(queryGroupPanel()).not.toBeNull();
    expect(isFullscreen()).toBe(true);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(queryGroupPanel()).toBeNull();
    expect(isFullscreen()).toBe(true);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(isFullscreen()).toBe(false);
  });

  it("closes the preview before a task list reopened on top of it", () => {
    renderDag(qubitTasks(256));
    openGroup("CheckT1");
    fireEvent.click(within(groupPanel()).getByRole("button", { name: /^1-CheckT1/ }));
    fireEvent.click(within(groupPanel()).getByRole("button", { name: "Close task list" }));
    expect(queryGroupPanel()).toBeNull();
    openGroup("CheckT1");
    expect(preview()).toHaveAttribute("aria-hidden", "false");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(queryGroupPanel()).not.toBeNull();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(queryGroupPanel()).toBeNull();
  });

  it("keeps the grouped view with an open task list accessible", async () => {
    renderDag(withStatus(qubitTasks(256), "completed", "running"));
    openGroup("CheckT1");
    fireEvent.click(within(groupPanel()).getByRole("radio", { name: "failed (3)" }));
    renderGroupNode("CheckT1");

    await expectNoA11yViolations();
  });
});

describe("ExecutionDAG individual view", () => {
  it("reads the full execution only once the user opens the view", () => {
    renderDag(qubitTasks(2));
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
    expect(mocks.executionRequests).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));
    expect(last(mocks.executionRequests)).toEqual({
      include_tasks: true,
      include_run_progress: false,
    });
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(8);
    expect(mocks.capturedProps?.edges).toHaveLength(6);
    expect(renderedNodes()[0].data).toMatchObject({ name: "0-CheckRabi", status: "failed" });
    expect(screen.getByText("Select a node to preview its result")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Grouped/ }));
    openGroup("CheckT2");
    expect(queryGroupPanel()).not.toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));
    expect(queryGroupPanel()).toBeNull();
  });

  it("keeps the grouped graph when the execution has passed the limit since the graph", () => {
    // The detail request answers later than the graph: 301 tasks against 300.
    const fixtures = Array.from({ length: 301 }, (_, index) => ({
      task_id: `task-${index}`,
      task_name: "CheckT1",
      qid: String(index),
      status: "running",
    }));
    mocks.tasks = fixtures;
    const layout = vi.spyOn(dagre, "layout");
    const dagOf = (count: number) => (
      <ExecutionDAG graph={graphOf(fixtures.slice(0, count))} pollInterval={5000} />
    );
    renderWithRouter(dagOf(300));
    const individual = screen.getByRole("button", { name: /Individual/ });
    expect(individual).toBeEnabled();

    fireEvent.click(individual);

    expect(mocks.executionRequests).not.toEqual([]);
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(1);
    expect(layout.mock.calls.map(([graph]) => graph.nodeCount())).toEqual([1]);
    expect(screen.getByRole("button", { name: /Individual/ })).toBeDisabled();
    expect(screen.queryByText("Loading individual tasks…")).toBeNull();
  });

  it("keeps the grouped graph on screen until the tasks have arrived", () => {
    mocks.isExecutionLoading = true;
    renderDag(qubitTasks(2));

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));

    expect(screen.getByText("Loading individual tasks…")).toBeTruthy();
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
  });
});

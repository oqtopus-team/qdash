import type { ComponentType, ReactNode } from "react";

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import dagre from "dagre";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionDAG } from "@/features/execution/ExecutionDAG";
import { MatrixCardContext } from "@/features/execution/ExecutionDagNodes";
import { buildQubitMatrix } from "@/features/execution/executionQubitMatrix";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";
import { filterTaskResults } from "@/lib/demo/demoTaskResults";
import type {
  ExecutionGraphTask,
  GetExecutionGraphParams,
  ListTaskResultsParams,
  TaskResultListItem,
} from "@/schemas";

import { type TaskFixture, graphOf, nodeIdOf } from "./executionGraphFixture";

const mocks = vi.hoisted(() => ({
  capturedProps: null as Record<string, unknown> | null,
  capturedControlsProps: null as Record<string, unknown> | null,
  fitView: vi.fn(),
  /** What the API holds: the list, the graph's tasks and the full execution are answered from these. */
  tasks: [] as unknown[],
  listRequests: [] as Record<string, unknown>[],
  /** The parameters of each enabled request for the graph with its tasks. */
  graphRequests: [] as unknown[],
  /** Whether each request for the full execution was enabled, by its parameters. */
  executionRequests: [] as unknown[],
  isExecutionLoading: false,
  /** Draw every node with its real component, inside the graph's context, instead of a button. */
  renderNodeTypes: false,
}));

vi.mock("@xyflow/react", () => {
  type FakeNode = {
    id: string;
    type?: string;
    data: Record<string, unknown>;
    position: { x: number; y: number };
  };
  type FakeReactFlowProps = {
    nodes?: FakeNode[];
    nodeTypes?: Record<string, ComponentType<{ data: Record<string, unknown> }>>;
    children?: ReactNode;
    onNodeClick?: (event: unknown, node: FakeNode) => void;
    [key: string]: unknown;
  };
  return {
    ReactFlow: (props: FakeReactFlowProps) => {
      mocks.capturedProps = props;
      return (
        <div data-testid="react-flow">
          {props.nodes?.map((node) => {
            const NodeComponent = mocks.renderNodeTypes
              ? props.nodeTypes?.[node.type ?? ""]
              : undefined;
            return NodeComponent ? (
              // A click inside the node bubbles to the flow's node click, as in React Flow.
              <div
                key={node.id}
                data-testid={`node-${node.id}`}
                onClick={(event) => props.onNodeClick?.(event, node)}
              >
                <NodeComponent data={node.data} />
              </div>
            ) : (
              <button
                key={node.id}
                type="button"
                data-testid={`node-${node.id}`}
                onClick={(event) => props.onNodeClick?.(event, node)}
              >
                {node.id}
              </button>
            );
          })}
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
    // The viewport bridge reads the flow's unzoomed, unpanned transform.
    useStoreApi: () => ({
      getState: () => ({ transform: [0, 0, 1] }),
      subscribe: () => () => {},
    }),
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
  useListTaskResults: (
    params: ListTaskResultsParams,
    options?: { query?: { enabled?: boolean } },
  ) => {
    if (options?.query?.enabled === false) {
      return { data: undefined, isLoading: false, isError: false };
    }
    mocks.listRequests.push(params);
    return { data: { data: answerList(params) }, isLoading: false, isError: false };
  },
}));

vi.mock("@/client/execution/execution", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/execution/execution")>()),
  useGetExecutionGraph: (
    _id: string,
    params: GetExecutionGraphParams,
    options?: { query?: { enabled?: boolean } },
  ) => {
    if (options?.query?.enabled === false) {
      return { data: undefined, isLoading: false, isError: false };
    }
    mocks.graphRequests.push(params);
    const graph = graphOf(mocks.tasks as TaskFixture[]);
    const tasks = params.include_tasks ? graphTasksOf(mocks.tasks as TaskFixture[]) : [];
    return { data: { data: { ...graph, tasks } }, isLoading: false, isError: false };
  },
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

/** The light task entries the graph lists with `include_tasks`. */
function graphTasksOf(fixtures: readonly TaskFixture[]): ExecutionGraphTask[] {
  return fixtures.map((task) => ({
    task_id: task.task_id,
    node_id: nodeIdOf(task),
    name: task.task_name,
    qid: task.qid ?? "",
    status: task.status ?? "completed",
    upstream_id: task.upstream_id ?? null,
    warning_count: task.warnings?.length ?? 0,
    elapsed_time: task.elapsed_time ?? null,
  }));
}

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

const MUX0 = [{ muxId: 0, qids: [0, 1, 2, 3] }] as const;

function dag(
  fixtures: readonly TaskFixture[],
  pollInterval: number | false = false,
  muxGroups?: readonly { muxId: number; qids: readonly number[] }[],
) {
  mocks.tasks = [...fixtures];
  return (
    <ExecutionDAG graph={graphOf(fixtures)} pollInterval={pollInterval} muxGroups={muxGroups} />
  );
}

const renderDag = (
  fixtures: readonly TaskFixture[],
  muxGroups?: readonly { muxId: number; qids: readonly number[] }[],
) => renderWithRouter(dag(fixtures, false, muxGroups));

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
  mocks.graphRequests = [];
  mocks.executionRequests = [];
  mocks.isExecutionLoading = false;
  mocks.renderNodeTypes = false;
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
      fitViewOptions: {
        padding: { top: "56px", bottom: "60px", left: "32px", right: "32px" },
        minZoom: 0.1,
        maxZoom: 1.5,
      },
    });
  });

  it("locks pan/zoom on the first click of the lock control", () => {
    renderIndividual();
    mocks.fitView.mockClear();

    fireEvent.click(screen.getByRole("button", { name: "Lock view" }));

    expect(mocks.fitView).toHaveBeenCalledWith({
      padding: { top: "56px", bottom: "60px", left: "32px", right: "32px" },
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
    isActive?: boolean;
    node: Record<string, unknown>;
    onShowFailed: (nodeId: string) => void;
  };
};

/** The drawn calls and steps, without the Start and End dots around them. */
function renderedNodes(): CapturedNode[] {
  return ((mocks.capturedProps?.nodes ?? []) as CapturedNode[]).filter(
    ({ type }) => type !== "terminal",
  );
}

type TerminalNode = { id: string; type?: string; data: { kind: string; status: string } };

function terminalNodes(): TerminalNode[] {
  return ((mocks.capturedProps?.nodes ?? []) as (CapturedNode | TerminalNode)[]).filter(
    (node): node is TerminalNode => node.type === "terminal",
  );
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
    // Three lines between the calls, and one from the Start dot and one to the End dot.
    expect(mocks.capturedProps?.edges).toHaveLength(5);
    // 1,024 tasks are past the individual view's layout cap: only the grouped view is offered,
    // so there is no view toggle to show.
    expect(screen.queryByRole("group", { name: "Graph view" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Individual/ })).toBeNull();
    expect(mocks.executionRequests).toEqual([]);
    expect(mocks.listRequests).toEqual([]);
    // The matrix cards read one light entry per task instead.
    expect(last(mocks.graphRequests)).toEqual({ include_qids: false, include_tasks: true });
    expect(screen.queryByRole("button", { name: "Full" })).toBeNull();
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
    expect(container).toHaveTextContent("250/256");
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

  it("offers no view toggle or matrix filter when every node is one task", () => {
    renderDag(qubitTasks(1));

    expect(screen.queryByRole("group", { name: "Graph view" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: /Filter qubits/ })).toBeNull();
    expect(mocks.graphRequests).toEqual([]);
    // Four calls between the Start and End dots.
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(6);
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
      expect.objectContaining({ nodes: [{ id: groupNode("CheckT1").id }], maxZoom: 2.2 }),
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
    expect(within(list).getAllByRole("listitem")).toHaveLength(50);
    expect(within(list).getAllByRole("listitem")[0]).toHaveTextContent("0-CheckT1");
    expect(within(panel).getByText("1–50 of 256")).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(groupNode("CheckT1").data.isSelected).toBe(true);

    fireEvent.click(within(panel).getByRole("button", { name: "Next page" }));
    expect(last(mocks.listRequests)).toMatchObject({ skip: 50, limit: 50 });
    expect(within(panel).getByText("51–100 of 256")).toBeTruthy();
    expect(within(list).getAllByRole("listitem")[0]).toHaveTextContent("50-CheckT1");

    fireEvent.click(within(panel).getByRole("radio", { name: "failed (3)" }));
    expect(last(mocks.listRequests)).toMatchObject({ status: "failed", skip: 0 });
    expect(within(panel).getByText("1–3 of 3")).toBeTruthy();
    expect(within(list).getAllByRole("listitem")).toHaveLength(3);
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
    expect(within(list).queryByRole("button", { name: /Open DAG for/ })).toBeNull();

    fireEvent.click(within(preview()).getByRole("button", { name: "View Q1 flow" }));
    expect(queryGroupPanel()).toBeNull();
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(last(mocks.listRequests)).toMatchObject({ execution_id: "exec-1", qid: "1" });
    expect(screen.getByRole("button", { name: "Clear qubit DAG filter" })).toBeTruthy();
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
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(6);
    expect(mocks.executionRequests).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));
    expect(last(mocks.executionRequests)).toEqual({
      include_tasks: true,
      include_run_progress: false,
    });
    // One node per task, and no Start or End dot.
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(8);
    expect(mocks.capturedProps?.edges).toHaveLength(6);
    expect(renderedNodes()[0].data).toMatchObject({ name: "0-CheckRabi", status: "failed" });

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
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(3);
    expect(layout.mock.calls.map(([graph]) => graph.nodeCount())).toEqual([1]);
    // Past the cap there is no individual view to offer, so the toggle goes with it.
    expect(screen.queryByRole("group", { name: "Graph view" })).toBeNull();
    expect(screen.queryByText("Loading individual tasks…")).toBeNull();
  });

  it("keeps the grouped graph on screen until the tasks have arrived", () => {
    mocks.isExecutionLoading = true;
    renderDag(qubitTasks(2));

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));

    expect(screen.getByText("Loading individual tasks…")).toBeTruthy();
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(6);
  });
});

/** The matrix card of a call, drawn with the matrix of `fixtures` and spies for its cells. */
function renderMatrixCard(taskName: string, fixtures: readonly TaskFixture[]) {
  const matrix = buildQubitMatrix(graphTasksOf(fixtures));
  if (!matrix) throw new Error("No targets in the fixtures");
  const onHoverCell = vi.fn();
  const onSelectCell = vi.fn();
  const onExpandNode = vi.fn();
  const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
    string,
    ComponentType<{ data: CapturedNode["data"] }>
  >;
  const GroupNode = nodeTypes.taskGroup;
  const { container } = render(
    <MatrixCardContext.Provider
      value={{
        matrix,
        visibility: null,
        hoveredQid: null,
        selectedQid: null,
        selectedTaskId: null,
        figureScopeKey: null,
        onHoverCell,
        onSelectCell,
        onExpandNode,
      }}
    >
      <GroupNode data={groupNode(taskName).data} />
    </MatrixCardContext.Provider>,
  );
  return { container, onHoverCell, onSelectCell, onExpandNode };
}

describe("ExecutionDAG qubit matrix", () => {
  it("frames the recorded graph with Start and End dots that show the outcome", () => {
    const { rerender } = renderWithRouter(
      dag(withStatus(qubitTasks(8), "completed", "running"), 5000),
    );

    expect(terminalNodes().map(({ id, data }) => [id, data.kind, data.status])).toEqual([
      ["terminal:start", "start", "running"],
      ["terminal:end", "end", "running"],
    ]);
    const edges = mocks.capturedProps?.edges as { source: string; target: string }[];
    expect(edges.filter(({ source }) => source === "terminal:start")).toEqual([
      expect.objectContaining({ target: groupNode("CheckRabi").id }),
    ]);
    expect(edges.filter(({ target }) => target === "terminal:end")).toEqual([
      expect.objectContaining({ source: groupNode("CheckRamsey").id }),
    ]);

    rerender(dag(qubitTasks(8), 5000));
    expect(terminalNodes()[1].data.status).toBe("failed");

    const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
      string,
      ComponentType<{ data: TerminalNode["data"] }>
    >;
    const Terminal = nodeTypes.terminal;
    const { container } = render(<Terminal data={{ kind: "end", status: "failed" }} />);
    expect(container).toHaveTextContent("End");
    expect(container.querySelector(".bg-error")).not.toBeNull();
  });

  it("draws each call as a matrix card once the graph's tasks are known", async () => {
    const graph = graphOf(qubitTasks(256));
    graph.nodes[1].elapsed_time = "0:05:00";
    mocks.tasks = qubitTasks(256);
    renderWithRouter(<ExecutionDAG graph={graph} pollInterval={false} />);
    // The layout leaves room for the cards, and the dots sit between them.
    expect(groupNode("CheckT1")).toMatchObject({ width: 216, height: 252 });

    const { container } = renderMatrixCard("CheckT1", qubitTasks(256));

    const card = container.firstElementChild as HTMLElement;
    expect(card.className).toContain("border-error/60");
    expect(within(container).getByRole("button", { name: "CheckT1" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(container).toHaveTextContent("253/256");
    expect(container).toHaveTextContent("Elapsed 0:05:00");
    expect(within(container).getByRole("button", { name: "3 failed, list them" })).toBeTruthy();
    expect(within(container).getByRole("img")).toHaveAttribute(
      "aria-label",
      "CheckT1 qubit matrix, 253 of 256 completed, 3 failed",
    );
    await expectNoA11yViolations(container);
  });

  it("opens a cell's task from the matrix and tells the other cards which qubit is hovered", () => {
    renderDag(qubitTasks(256));
    const { container, onHoverCell, onSelectCell } = renderMatrixCard("CheckT1", qubitTasks(256));
    const outerClick = vi.fn();
    document.body.addEventListener("click", outerClick);
    try {
      const canvas = within(container).getByRole("img");
      // 256 targets fill a 16 by 16 grid of 12px cells; Q1 is the second cell of the first row.
      fireEvent.mouseMove(canvas, { clientX: 18, clientY: 6 });
      expect(onHoverCell).toHaveBeenCalledExactlyOnceWith(
        groupNode("CheckT1").id,
        expect.objectContaining({ cell: expect.objectContaining({ qid: "1", taskId: "t-257" }) }),
      );
      fireEvent.mouseMove(canvas, { clientX: 20, clientY: 8 });
      expect(onHoverCell).toHaveBeenCalledTimes(1);

      fireEvent.click(canvas, { clientX: 18, clientY: 6 });
      expect(onSelectCell).toHaveBeenCalledExactlyOnceWith(
        groupNode("CheckT1").id,
        expect.objectContaining({ taskId: "t-257", status: "failed" }),
      );
      // The click stays in the matrix; the node's own click would list every task.
      expect(outerClick).not.toHaveBeenCalled();

      fireEvent.mouseLeave(canvas);
      expect(onHoverCell).toHaveBeenLastCalledWith(groupNode("CheckT1").id, null);
    } finally {
      document.body.removeEventListener("click", outerClick);
    }
  });

  it("asks to expand a card's matrix without listing its tasks", () => {
    renderDag(qubitTasks(256));
    const { container, onExpandNode } = renderMatrixCard("CheckT1", qubitTasks(256));
    const outerClick = vi.fn();
    document.body.addEventListener("click", outerClick);
    try {
      const expand = within(container).getByRole("button", { name: "Expand CheckT1" });
      expect(expand).toHaveAttribute("title", "Expand matrix");

      fireEvent.click(expand);

      expect(onExpandNode).toHaveBeenCalledExactlyOnceWith(groupNode("CheckT1").id);
      expect(outerClick).not.toHaveBeenCalled();
    } finally {
      document.body.removeEventListener("click", outerClick);
    }
  });

  it("expands a call's matrix into a dialog that steps through the calls and opens a cell", () => {
    mocks.renderNodeTypes = true;
    renderDag(qubitTasks(256), MUX0);
    expect(screen.queryByRole("dialog")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Expand CheckT1" }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAccessibleName("CheckT1");
    expect(dialog).toHaveTextContent("253/256");
    // The card's expand button does not open the call's task list as the card itself would.
    expect(queryGroupPanel()).toBeNull();
    const canvas = within(dialog).getByRole("application", {
      name: "CheckT1 qubit matrix, 253 of 256 completed, 3 failed, expanded",
    });
    expect(canvas).toBeTruthy();
    // The dialog shares the toolbar's filter.
    fireEvent.change(within(dialog).getByRole("combobox", { name: "Filter qubits or MUX" }), {
      target: { value: "mux0" },
    });
    expect(within(dialog).getByRole("status")).toHaveTextContent("4 / 256");
    fireEvent.click(within(dialog).getByRole("button", { name: "Clear qubit filter" }));

    fireEvent.click(within(dialog).getByRole("button", { name: "Next call" }));
    expect(screen.getByRole("dialog")).toHaveAccessibleName("CheckT2");
    fireEvent.click(within(dialog).getByRole("button", { name: "Previous call" }));
    expect(screen.getByRole("dialog")).toHaveAccessibleName("CheckT1");

    const search = within(dialog).getByRole("searchbox", { name: "Jump to target" });
    fireEvent.change(search, { target: { value: "Q1" } });
    fireEvent.submit(search.closest("form")!);
    fireEvent.click(within(dialog).getByRole("button", { name: "Open details" }));

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(preview()).toHaveAttribute("aria-hidden", "false");
    expect(screen.getByRole("heading", { level: 2, name: "CheckT1" })).toBeTruthy();
    expect(groupNode("CheckT1").data.isActive).toBe(true);
  });

  it("filters the matrix from the toolbar and offers the failed filter only while qubits failed", () => {
    const { rerender } = renderWithRouter(dag(qubitTasks(256), 5000, MUX0));
    const layout = vi.spyOn(dagre, "layout");

    // An input with a datalist is a combobox.
    const filter = screen.getByRole("combobox", { name: "Filter qubits or MUX" });
    expect(filter).toHaveAttribute("placeholder", "0-15, mux0, Q4…");
    expect(filter).toHaveAttribute("list");
    expect(screen.queryByRole("button", { name: "Clear qubit filter" })).toBeNull();
    fireEvent.change(filter, { target: { value: "mux0" } });
    expect(screen.getByRole("button", { name: "Clear qubit filter" })).toBeTruthy();

    const failed = screen.getByRole("button", { name: "3 failed" });
    expect(failed).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(failed);
    expect(failed).toHaveAttribute("aria-pressed", "true");
    // Filtering only redraws the cells.
    expect(layout).not.toHaveBeenCalled();

    mocks.tasks = qubitTasks(256).map((task) => ({ ...task, status: "completed" }));
    rerender(
      <ExecutionDAG
        graph={graphOf(mocks.tasks as TaskFixture[])}
        pollInterval={5000}
        muxGroups={MUX0}
      />,
    );
    expect(screen.queryByRole("button", { name: /failed$/ })).toBeNull();
    expect(screen.getByRole("combobox", { name: "Filter qubits or MUX" })).toHaveValue("mux0");
  });

  it("shows the page's filter and reports what is typed into it", () => {
    const onMatrixQueryChange = vi.fn();
    const onFailedOnlyChange = vi.fn();
    mocks.tasks = qubitTasks(256);
    const { rerender } = renderWithRouter(
      <ExecutionDAG
        graph={graphOf(mocks.tasks as TaskFixture[])}
        pollInterval={false}
        matrixQuery="mux0"
        onMatrixQueryChange={onMatrixQueryChange}
        failedOnly={false}
        onFailedOnlyChange={onFailedOnlyChange}
        muxGroups={MUX0}
      />,
    );
    const filter = screen.getByRole("combobox", { name: "Filter qubits or MUX" });
    expect(filter).toHaveValue("mux0");
    // MUX 0 is four qubits.
    expect(screen.getByRole("status")).toHaveTextContent("4 / 256");

    fireEvent.change(filter, { target: { value: "0-7" } });
    expect(onMatrixQueryChange).toHaveBeenCalledExactlyOnceWith("0-7");
    // What was typed shows until the page hands it back.
    expect(filter).toHaveValue("0-7");
    fireEvent.click(screen.getByRole("button", { name: "3 failed" }));
    expect(onFailedOnlyChange).toHaveBeenCalledExactlyOnceWith(true);

    rerender(
      <ExecutionDAG
        graph={graphOf(mocks.tasks as TaskFixture[])}
        pollInterval={false}
        matrixQuery="0-7"
        onMatrixQueryChange={onMatrixQueryChange}
        failedOnly
        onFailedOnlyChange={onFailedOnlyChange}
      />,
    );
    expect(screen.getByRole("button", { name: "3 failed" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("status")).toHaveTextContent("3 / 256");
  });
});

describe("ExecutionDAG shared selection", () => {
  it("rings the call selected on the page and tells it which call a task list opens", () => {
    const onSelectCall = vi.fn();
    mocks.tasks = qubitTasks(256);
    const graph = graphOf(mocks.tasks as TaskFixture[]);
    const callOf = (type: string) =>
      nodeIdOf({ task_name: type, invocation: { step_id: "calibrate", call_id: type } });
    const { rerender } = renderWithRouter(
      <ExecutionDAG
        graph={graph}
        pollInterval={false}
        selectedNodeId={callOf("CheckT2")}
        onSelectCall={onSelectCall}
      />,
    );
    expect(groupNode("CheckT2").data.isActive).toBe(true);
    expect(groupNode("CheckT1").data.isActive).toBe(false);
    const card = renderGroupNode("CheckT2").firstElementChild as HTMLElement;
    expect(card.className).toContain("ring-primary/40");
    expect(card).toHaveAttribute("aria-current", "true");

    openGroup("CheckT1");
    expect(onSelectCall).toHaveBeenCalledExactlyOnceWith(groupNode("CheckT1").id);

    rerender(
      <ExecutionDAG
        graph={graph}
        pollInterval={false}
        selectedNodeId={groupNode("CheckT1").id}
        onSelectCall={onSelectCall}
      />,
    );
    // An open list keeps the solid ring of its own.
    const open = renderGroupNode("CheckT1").firstElementChild as HTMLElement;
    expect(open.className).toContain("ring-primary ");
    expect(open).not.toHaveAttribute("aria-current");
  });
});

describe("ExecutionDAG task navigator", () => {
  const navigator = () => screen.getByRole("toolbar", { name: "Task navigator" });
  const callSelect = () => within(navigator()).getByRole("combobox", { name: "Jump to task call" });

  it("steps through the calls, wrapping around, and centers the picked one", async () => {
    const onSelectCall = vi.fn();
    mocks.tasks = qubitTasks(8);
    renderWithRouter(
      <ExecutionDAG
        graph={graphOf(mocks.tasks as TaskFixture[])}
        pollInterval={false}
        onSelectCall={onSelectCall}
      />,
    );
    expect(navigator()).toHaveTextContent("–/4");
    expect(callSelect()).toHaveValue("");

    fireEvent.click(within(navigator()).getByRole("button", { name: "Next call" }));
    expect(onSelectCall).toHaveBeenLastCalledWith(groupNode("CheckRabi").id);
    expect(groupNode("CheckRabi").data.isActive).toBe(true);
    expect(callSelect()).toHaveValue(groupNode("CheckRabi").id);
    expect(navigator()).toHaveTextContent("1/4");
    await waitFor(() =>
      expect(mocks.fitView).toHaveBeenLastCalledWith(
        expect.objectContaining({ nodes: [{ id: groupNode("CheckRabi").id }], maxZoom: 2.2 }),
      ),
    );

    fireEvent.click(within(navigator()).getByRole("button", { name: "Previous call" }));
    expect(groupNode("CheckRamsey").data.isActive).toBe(true);
    expect(navigator()).toHaveTextContent("4/4");

    fireEvent.change(callSelect(), { target: { value: groupNode("CheckT2").id } });
    expect(groupNode("CheckT2").data.isActive).toBe(true);
    expect(navigator()).toHaveTextContent("3/4");

    fireEvent.keyDown(window, { key: "]" });
    expect(groupNode("CheckRamsey").data.isActive).toBe(true);
    fireEvent.keyDown(window, { key: "[" });
    fireEvent.keyDown(window, { key: "[" });
    expect(groupNode("CheckT1").data.isActive).toBe(true);
    // Typing a bracket into the filter is not a step.
    fireEvent.keyDown(screen.getByRole("combobox", { name: "Filter qubits" }), {
      key: "]",
    });
    expect(groupNode("CheckT1").data.isActive).toBe(true);
    expect(onSelectCall).toHaveBeenCalledTimes(6);
  });

  it("jumps through the failed tasks, opening each with its call and qubit", () => {
    const onSelectCall = vi.fn();
    const onSelectTarget = vi.fn();
    mocks.tasks = qubitTasks(8);
    renderWithRouter(
      <ExecutionDAG
        graph={graphOf(mocks.tasks as TaskFixture[])}
        pollInterval={false}
        onSelectCall={onSelectCall}
        onSelectTarget={onSelectTarget}
      />,
    );
    // Three qubits failed every one of the four calls.
    const jump = () => within(navigator()).getByRole("button", { name: /failed/i });
    expect(jump()).toHaveTextContent("Next failed (12)");

    fireEvent.click(jump());
    expect(jump()).toHaveTextContent("Failed 1/12");
    expect(onSelectCall).toHaveBeenLastCalledWith(groupNode("CheckRabi").id);
    expect(onSelectTarget).toHaveBeenLastCalledWith("0");
    expect(preview()).toHaveAttribute("aria-hidden", "false");

    fireEvent.click(jump());
    fireEvent.click(jump());
    expect(jump()).toHaveTextContent("Failed 3/12");
    expect(onSelectTarget).toHaveBeenLastCalledWith("2");

    fireEvent.click(jump());
    expect(jump()).toHaveTextContent("Failed 4/12");
    expect(onSelectCall).toHaveBeenLastCalledWith(groupNode("CheckT1").id);
    expect(onSelectTarget).toHaveBeenLastCalledWith("0");

    // Closing the preview forgets the place; the next jump starts over.
    fireEvent.keyDown(window, { key: "Escape" });
    expect(jump()).toHaveTextContent("Next failed (12)");
  });

  it("offers no failed jump when nothing failed, and no navigator off the grouped view", () => {
    mocks.tasks = qubitTasks(8).map((task) => ({ ...task, status: "completed" }));
    const { unmount } = renderWithRouter(
      <ExecutionDAG graph={graphOf(mocks.tasks as TaskFixture[])} pollInterval={false} />,
    );
    expect(within(navigator()).queryByRole("button", { name: /failed/i })).toBeNull();
    unmount();

    renderIndividual();
    expect(screen.queryByRole("toolbar", { name: "Task navigator" })).toBeNull();
  });

  it("keeps the navigator accessible", async () => {
    mocks.tasks = withStatus(qubitTasks(8), "completed", "running");
    renderWithRouter(
      <ExecutionDAG graph={graphOf(mocks.tasks as TaskFixture[])} pollInterval={5000} />,
    );
    expect(within(navigator()).getByRole("button", { name: "Focus running" })).toBeTruthy();
    await expectNoA11yViolations(navigator());
  });
});

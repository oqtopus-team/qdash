import type { ComponentType, ReactNode } from "react";

import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import dagre from "dagre";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionDAG } from "@/features/execution/ExecutionDAG";
import { collapsedEdges, dagSteps } from "@/features/execution/executionDagSteps";
import type { PlannedWorkflow } from "@/features/execution/usePlannedWorkflow";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { type TaskFixture, graphNode, graphOf } from "./executionGraphFixture";
import {
  policySplitOverviewFixture,
  twoCallOverviewFixture,
  workflowOverviewFixture,
} from "./workflowOverviewFixture";

type FlowNode = {
  id: string;
  type: string;
  position: { x: number; y: number };
  data: Record<string, unknown>;
};
type FlowEdge = { id: string; label?: string; style: { strokeDasharray?: string } };

const mocks = vi.hoisted(() => ({
  props: null as Record<string, unknown> | null,
  mounts: 0,
  fitView: vi.fn(),
}));

vi.mock("@xyflow/react", async () => {
  const { useEffect } = await import("react");
  return {
    ReactFlow: (props: {
      nodes: FlowNode[];
      children?: ReactNode;
      onNodeClick: (event: unknown, node: FlowNode) => void;
    }) => {
      mocks.props = props;
      useEffect(() => {
        mocks.mounts += 1;
      }, []);
      return (
        <div data-testid="react-flow">
          {props.nodes.map((node) => (
            <button key={node.id} type="button" onClick={(e) => props.onNodeClick(e, node)}>
              node {node.id}
            </button>
          ))}
          {props.children}
        </div>
      );
    },
    Background: () => null,
    Controls: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
    ControlButton: ({ children, ...props }: { children?: ReactNode }) => (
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
vi.mock("@/features/task-results/TaskResultPreviewSidebar", () => ({
  TaskResultPreviewSidebar: () => null,
}));
vi.mock("@/features/execution/ExecutionDAGGroupPanel", () => ({
  ExecutionDAGGroupPanel: ({ node }: { node: { node_id: string } }) => (
    <div data-testid="group-panel">{node.node_id}</div>
  ),
}));
vi.mock("@/hooks/useBrowseQueries", () => ({
  useBrowseProject: () => ({ projectId: null, isPending: false }),
  useBrowseExecution: () => ({ data: undefined, isError: false }),
  useBrowseExecutionGraph: () => ({ data: undefined, isLoading: false, isError: false }),
  useBrowseTaskResultList: () => ({ data: undefined, isLoading: false, isError: false }),
}));

const task = (
  step_id: string,
  call_id: string,
  status = "completed",
  upstream_id?: string,
): TaskFixture => ({
  task_id: `${step_id}-${call_id}`,
  task_name: call_id,
  qid: "0",
  status,
  upstream_id,
  invocation: { step_id, call_id },
});

/** coarse: Rabi → T1; fine: Ramsey → Echo, after T1. */
const twoSteps = (echo = "running") => [
  task("coarse", "Rabi"),
  task("coarse", "T1", "failed", "coarse-Rabi"),
  task("fine", "Ramsey", "completed", "coarse-T1"),
  task("fine", "Echo", echo, "fine-Ramsey"),
];

const planned = (): PlannedWorkflow => ({
  overview: workflowOverviewFixture(),
  executionHref: (id) => `/execution/64Q/${id}`,
});

const dag = (fixtures: readonly TaskFixture[], workflow: PlannedWorkflow | null = null) => (
  <ExecutionDAG
    graph={{ ...graphOf(fixtures), execution_id: "exec-2" }}
    pollInterval={5000}
    planned={workflow}
  />
);

/** The drawn calls, steps and planned steps, without the Start and End dots around them. */
const nodes = () =>
  ((mocks.props?.nodes ?? []) as FlowNode[]).filter(({ type }) => type !== "terminal");
const edges = () => mocks.props?.edges as FlowEdge[];
const ids = () => nodes().map(({ id }) => id);
const callId = (step: string, call: string) => JSON.stringify(["call", step, call]);
const stepId = (step: string) => JSON.stringify(["step", step]);
const stepButton = (name: RegExp) =>
  within(screen.getByRole("group", { name: "Steps" })).getByRole("button", { name });
const clickNode = (id: string) =>
  fireEvent.click(screen.getByRole("button", { name: `node ${id}` }));

/** Draws the real component of a node, which the mocked canvas does not. */
function renderNode(node: FlowNode) {
  const types = mocks.props?.nodeTypes as Record<string, ComponentType<{ data: unknown }>>;
  const NodeView = types[node.type];
  return renderWithRouter(<NodeView data={node.data} />).container;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
  mocks.props = null;
  mocks.mounts = 0;
  mocks.fitView.mockClear();
});

describe("ExecutionDAG steps", () => {
  it("collapses one step into a node that keeps its place in the order", async () => {
    const { container } = renderWithRouter(dag(twoSteps()));
    expect(ids()).toHaveLength(4);
    await expectNoA11yViolations(container);

    const coarse = stepButton(/^coarse/);
    expect(coarse).toHaveAttribute("aria-expanded", "true");
    fireEvent.click(coarse);

    expect(coarse).toHaveAttribute("aria-expanded", "false");
    expect(ids()).toEqual([callId("fine", "Ramsey"), callId("fine", "Echo"), stepId("coarse")]);
    expect(
      edges()
        .map(({ id }) => id)
        .sort(),
    ).toEqual(
      [
        `terminal:start->${stepId("coarse")}`,
        `${stepId("coarse")}->${callId("fine", "Ramsey")}`,
        `${callId("fine", "Ramsey")}->${callId("fine", "Echo")}`,
        `${callId("fine", "Echo")}->terminal:end`,
      ].sort(),
    );
    const view = renderNode(nodes()[2]);
    expect(view).toHaveTextContent("2 calls");
    expect(view).toHaveTextContent("1/2");
    expect(view).toHaveTextContent("1 failed");
  });

  it("expands a collapsed step when its node is selected", () => {
    renderWithRouter(dag(twoSteps()));
    fireEvent.click(screen.getByRole("button", { name: "Collapse all steps" }));
    expect(ids()).toEqual([stepId("coarse"), stepId("fine")]);

    clickNode(stepId("fine"));

    expect(ids()).toEqual([callId("fine", "Ramsey"), callId("fine", "Echo"), stepId("coarse")]);
    fireEvent.click(screen.getByRole("button", { name: "Collapse all steps" }));
    fireEvent.click(screen.getByRole("button", { name: "Expand all steps" }));
    expect(ids()).toHaveLength(4);
  });

  it("closes the task list of a call that its step hides", () => {
    renderWithRouter(dag(twoSteps()));
    clickNode(callId("coarse", "T1"));
    expect(screen.getByTestId("group-panel")).toBeTruthy();
    fireEvent.click(stepButton(/^coarse/));
    expect(screen.queryByTestId("group-panel")).toBeNull();
  });

  it("keeps the layout, the viewport and the collapsed steps when only statuses change", () => {
    vi.useFakeTimers();
    const layout = vi.spyOn(dagre, "layout");
    const { rerender } = renderWithRouter(dag(twoSteps()));
    fireEvent.click(stepButton(/^coarse/));
    act(() => void vi.runAllTimers());
    // The view follows the collapse the user asked for, on the same canvas.
    expect(mocks.fitView).toHaveBeenLastCalledWith(
      expect.objectContaining({ nodes: [{ id: stepId("coarse") }] }),
    );
    expect(mocks.mounts).toBe(1);
    mocks.fitView.mockClear();
    const before = nodes().map(({ id, position }) => [id, position]);
    const layouts = layout.mock.calls.length;

    rerender(dag(twoSteps("completed")));
    act(() => void vi.runAllTimers());

    expect(nodes().map(({ id, position }) => [id, position])).toEqual(before);
    expect(layout).toHaveBeenCalledTimes(layouts);
    expect(mocks.fitView).not.toHaveBeenCalled();
  });

  it("focuses the node of a collapsed step with a running task", () => {
    renderWithRouter(dag(twoSteps()));
    fireEvent.click(screen.getByRole("button", { name: "Collapse all steps" }));
    fireEvent.click(screen.getByRole("button", { name: "Focus running" }));
    expect(mocks.fitView).toHaveBeenLastCalledWith(
      expect.objectContaining({ nodes: [{ id: stepId("fine") }] }),
    );
  });

  it("offers no step controls for a graph of one step", () => {
    renderWithRouter(dag(twoSteps().slice(0, 2)));
    expect(screen.queryByRole("group", { name: "Steps" })).toBeNull();
  });
});

describe("collapsedEdges", () => {
  it("joins the edges between two collapsed steps and leaves calls without a step alone", () => {
    const node = (id: string, step_id?: string) =>
      graphNode({ node_id: id, task_name: id, step_id });
    const steps = dagSteps([node("a1", "a"), node("a2", "a"), node("b1", "b"), node("free")]);
    expect(steps.map(({ stepId: id }) => id)).toEqual(["a", "b"]);
    const edge = (source: string, target: string) => ({ source, target, count: 1 });
    expect(
      collapsedEdges(
        [edge("a1", "a2"), edge("a1", "b1"), edge("a2", "b1"), edge("b1", "free")],
        steps,
      ),
    ).toEqual([
      { source: stepId("a"), target: stepId("b") },
      { source: stepId("b"), target: "free" },
    ]);
  });
});

describe("ExecutionDAG planned workflow", () => {
  const show = (source: "Actual" | "Planned") =>
    fireEvent.click(
      within(screen.getByRole("group", { name: "Graph source" })).getByRole("button", {
        name: source,
      }),
    );
  const plannedSteps = () => nodes().filter(({ type }) => type === "plannedStep");

  it("offers no plan for an execution without a recorded workflow", () => {
    renderWithRouter(dag(twoSteps()));
    expect(screen.queryByRole("group", { name: "Graph source" })).toBeNull();
  });

  it("draws the recorded tasks first and never both graphs at once", async () => {
    const { container } = renderWithRouter(dag(twoSteps(), planned()));
    const recorded = ids();
    expect(nodes().every(({ type }) => type === "taskGroup")).toBe(true);
    expect(screen.queryByRole("list", { name: "Legend" })).toBeNull();

    show("Planned");

    expect(screen.getByRole("list", { name: "Legend" })).toBeTruthy();
    expect(plannedSteps().map(({ id }) => id)).toEqual([
      "configure_all",
      "coarse",
      "filter_by_t1",
      "sync",
      "fine",
      "zx90",
      "rb",
      "park",
    ]);
    expect(ids().filter((id) => recorded.includes(id))).toEqual([]);
    expect(screen.queryByRole("group", { name: "Steps" })).toBeNull();
    await expectNoA11yViolations(container);

    show("Actual");
    expect(ids()).toEqual(recorded);
  });

  it("dashes the order each target follows on its own and draws barriers solid", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    show("Planned");
    const dashed = edges().filter(({ style }) => style.strokeDasharray);
    expect(dashed.map(({ id }) => id).sort()).toEqual(["coarse->filter_by_t1", "zx90->rb"]);
    // One line per step and the next, however many reasons order them.
    expect(edges()).toHaveLength(7);
    const legend = screen.getByRole("list", { name: "Legend" });
    expect(legend).toHaveTextContent("Each target continues on its own");
    expect(legend).toHaveTextContent("Filter: each target goes on only if its own result passes");
    expect(legend).toHaveTextContent("Every target waits: barrier, planning or hardware mode");
  });

  it("tells filters, barriers, planning boundaries and hardware modes apart", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    show("Planned");
    const step = (key: string) => renderNode(nodes().find(({ id }) => id === key)!);

    expect(step("filter_by_t1")).toHaveTextContent("t1 ≥ 20, reads coarse.CheckT1");
    expect(step("filter_by_t1")).toHaveTextContent("12 of 14 qubits passed · 2 excluded");
    expect(step("sync")).toHaveTextContent("Explicit barrier");
    expect(step("configure_all")).toHaveTextContent("Hardware mode barrier");

    const edge = (id: string) => edges().find((entry) => entry.id === id)!;
    const conditional = edge("coarse->filter_by_t1").style.strokeDasharray;
    expect(conditional).not.toBe(edge("zx90->rb").style.strokeDasharray);
    expect(edges().filter(({ label }) => label)).toEqual([
      expect.objectContaining({ id: "fine->zx90", label: "Planning" }),
    ]);
  });

  it("says where another scheduling policy split the segments", () => {
    renderWithRouter(dag(twoSteps(), { ...planned(), overview: policySplitOverviewFixture() }));
    show("Planned");
    expect(edges().filter(({ label }) => label)).toEqual([
      expect.objectContaining({ id: "fine->zx90", label: "Policy" }),
    ]);
    const frames = nodes().filter(({ type }) => type === "segmentFrame");
    expect(renderNode(frames[1])).toHaveTextContent(
      "Segment 2 · running · on another scheduling policy",
    );
  });

  it("outlines each segment around its steps, but no barrier", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    show("Planned");
    const frames = nodes().filter(({ type }) => type === "segmentFrame");
    expect(frames).toHaveLength(2);
    expect(frames.map((frame) => renderNode(frame).textContent)).toEqual([
      "Segment 1 · completed · 2 left out by a filter · 1 after a failure",
      "Segment 2 · running · planned from every earlier result",
    ]);
  });

  it("marks this execution's steps, links to started ones, and names those not started", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    show("Planned");
    const step = (key: string) => within(renderNode(nodes().find(({ id }) => id === key)!));

    expect(step("zx90").getByText("This execution")).toBeTruthy();
    expect(step("coarse").getByRole("link", { name: "Open coarse" })).toHaveAttribute(
      "href",
      "/execution/64Q/exec-1",
    );
    const last = step("park");
    expect(last.getByText("not started")).toBeTruthy();
    expect(last.getByText("Hardware mode barrier")).toBeTruthy();
    expect(last.queryByRole("link")).toBeNull();
  });

  it("counts each step's own tasks, and none for a step that has not started", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    show("Planned");
    const step = (key: string) => renderNode(nodes().find(({ id }) => id === key)!);
    expect(step("zx90")).toHaveTextContent("8/12 tasks completed · 1 failed · 3 running");
    expect(step("rb")).not.toHaveTextContent("completed");
  });

  it("draws the calls of a Python flow apart, with no line between them", () => {
    renderWithRouter(dag(twoSteps(), { ...planned(), overview: twoCallOverviewFixture() }));
    show("Planned");
    expect(new Set(ids()).size).toBe(ids().length);
    expect(edges().map(({ id }) => id)).toEqual(
      ["call-1", "call-2"].flatMap((call) => [
        `${call}:filter_by_t1->${call}:park`,
        `${call}:rabi->${call}:t1`,
        `${call}:t1->${call}:filter_by_t1`,
      ]),
    );
    const frames = nodes().filter(({ type }) => type === "segmentFrame");
    expect(frames.map((frame) => renderNode(frame).textContent)).toEqual([
      "Call 1 · Segment 1 · failed",
      "Call 2 · Segment 1 · running",
    ]);
    const filter = nodes().find(({ id }) => id === "call-2:filter_by_t1")!;
    // It reads a step further back, which it names instead of a second line drawn to it.
    expect(renderNode(filter)).toHaveTextContent("succeeded, reads rabi");
  });

  it("opens the plan on this execution and the segments beside it", () => {
    vi.useFakeTimers();
    renderWithRouter(dag(twoSteps(), planned()));
    act(() => void vi.runAllTimers());
    expect(mocks.fitView.mock.lastCall?.[0]).not.toHaveProperty("nodes");
    show("Planned");
    act(() => void vi.runAllTimers());
    expect(mocks.fitView).toHaveBeenLastCalledWith(
      expect.objectContaining({
        nodes: ["coarse", "filter_by_t1", "sync", "fine", "zx90", "rb", "park"].map((id) => ({
          id,
        })),
      }),
    );
  });

  it("opens no task list from a planned step and closes the one that was open", () => {
    renderWithRouter(dag(twoSteps(), planned()));
    clickNode(callId("coarse", "T1"));
    show("Planned");
    expect(screen.queryByTestId("group-panel")).toBeNull();
    clickNode("coarse");
    expect(screen.queryByTestId("group-panel")).toBeNull();
  });

  it("lays the plan out once while the run advances", () => {
    const workflow = planned();
    const { rerender } = renderWithRouter(dag(twoSteps(), workflow));
    show("Planned");
    const before = plannedSteps().map(({ position }) => position);
    const layout = vi.spyOn(dagre, "layout");

    const advanced = planned();
    advanced.overview.segments[2].steps[1].status = "running";
    rerender(dag(twoSteps(), advanced));

    expect(layout).not.toHaveBeenCalled();
    expect(plannedSteps().map(({ position }) => position)).toEqual(before);
    expect(plannedSteps()[6].data.step).toMatchObject({ status: "running" });
  });

  it("hides the Planned toggle for a single-segment execution once tasks are recorded", () => {
    const workflow = planned();
    const [segment] = workflow.overview.segments.filter(
      ({ execution_id }) => execution_id === "exec-2",
    );
    workflow.overview.segments = [segment];
    workflow.overview.edges = [];
    renderWithRouter(dag(twoSteps(), workflow));

    expect(screen.queryByRole("button", { name: "Planned" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Actual" })).toBeNull();
  });

  it("offers the plan of a single segment with a filter, which no recorded task shows", () => {
    const workflow = { ...planned(), overview: twoCallOverviewFixture() };
    workflow.overview.segments = [{ ...workflow.overview.segments[2], execution_id: "exec-2" }];
    workflow.overview.edges = [];
    renderWithRouter(dag(twoSteps(), workflow));
    expect(screen.getByRole("button", { name: "Planned" })).toBeTruthy();
  });

  it("draws steps named after a property of every object, planned and recorded", () => {
    const workflow = planned();
    const [segment, ...rest] = workflow.overview.segments.filter(({ steps }) => steps.length > 1);
    const [first, second] = segment.steps;
    workflow.overview.segments = [
      {
        ...segment,
        steps: [
          { ...first, key: "constructor", name: "constructor" },
          { ...second, key: "b", name: "b" },
        ],
      },
      ...rest,
    ];
    workflow.overview.edges = [
      { ...workflow.overview.edges[0], from_key: "constructor", to_key: "b" },
    ];
    renderWithRouter(
      dag(
        [task("constructor", "Rabi"), task("b", "T1", "completed", "constructor-Rabi")],
        workflow,
      ),
    );
    fireEvent.click(screen.getByRole("button", { name: "Collapse all steps" }));
    expect(ids()).toEqual([stepId("constructor"), stepId("b")]);

    show("Planned");

    const [constructor, b] = plannedSteps();
    expect([constructor.id, b.id]).toEqual(["constructor", "b"]);
    expect(b.position.x).toBeGreaterThan(constructor.position.x);
  });

  it("does not lay the plan out until it is drawn", () => {
    const layout = vi.spyOn(dagre, "layout");
    renderWithRouter(dag([], planned()));
    expect(layout).not.toHaveBeenCalled();
    show("Planned");
    expect(layout).toHaveBeenCalledTimes(1);
  });

  it("leaves fullscreen from a recorded graph without tasks", async () => {
    const { container } = renderWithRouter(dag([], planned()));
    show("Planned");
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    expect(document.body.style.overflow).toBe("hidden");

    show("Actual");

    expect(screen.getByText("Waiting for the first task")).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Execution Flow" })).toBeTruthy();
    await expectNoA11yViolations(container);
    fireEvent.click(screen.getByRole("button", { name: "Exit fullscreen" }));
    expect(document.body.style.overflow).toBe("");
    expect(screen.queryByRole("heading", { name: "Execution Flow" })).toBeNull();
    expect(screen.getByText("Waiting for the first task")).toBeTruthy();

    show("Planned");
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    show("Actual");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(document.body.style.overflow).toBe("");
  });

  it("shows the plan before the first task is recorded", () => {
    renderWithRouter(dag([], planned()));
    expect(screen.getByText("Waiting for the first task")).toBeTruthy();
    show("Planned");
    expect(plannedSteps()).toHaveLength(8);
    show("Actual");
    expect(screen.getByText("Waiting for the first task")).toBeTruthy();
  });
});

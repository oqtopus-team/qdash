import type { ReactNode } from "react";

import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExecutionDAG } from "@/features/execution/ExecutionDAG";
import type { ExecutionDagTask } from "@/features/execution/executionDagGroups";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

const mocks = vi.hoisted(() => ({
  capturedProps: null as Record<string, unknown> | null,
  capturedControlsProps: null as Record<string, unknown> | null,
  fitView: vi.fn(),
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

vi.mock("@/client/task/task", () => ({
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

const tasks = [
  {
    task_id: "task-1",
    name: "CheckT1",
    status: "completed",
    input_parameters: { shots: 1000 },
  },
  {
    task_id: "task-2",
    name: "CheckT2",
    status: "running",
    upstream_id: "task-1",
  },
];

afterEach(() => {
  cleanup();
  mocks.capturedProps = null;
  mocks.capturedControlsProps = null;
  mocks.fitView.mockClear();
});

describe("ExecutionDAG lock control", () => {
  it("starts unlocked with pan/zoom enabled and node dragging disabled", () => {
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
    const { container } = renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
      renderWithRouter(<ExecutionDAG tasks={tasks} />);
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
    const { container } = renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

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
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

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

const TASK_TYPES = ["CheckRabi", "CheckT1", "CheckT2", "CheckRamsey"];

/**
 * One run of each task type per qubit, each run downstream of the previous type on the same
 * qubit. The first three qubits fail every task, and qubit 0 warns on CheckT1.
 */
function qubitTasks(qubits: number, withInvocation = true): ExecutionDagTask[] {
  return TASK_TYPES.flatMap((type, typeIndex) =>
    Array.from({ length: qubits }, (_, qid) => {
      const index = typeIndex * qubits + qid;
      return {
        task_id: `t-${index}`,
        name: `${qid}-${type}`,
        status: qid < 3 ? "failed" : "completed",
        upstream_id: typeIndex > 0 ? `t-${index - qubits}` : undefined,
        warnings:
          type === "CheckT1" && qid === 0 ? [{ code: "weak_peak", message: "Weak peak" }] : [],
        invocation: withInvocation ? { step_id: "calibrate", call_id: type } : undefined,
      };
    }),
  );
}

type CapturedNode = { id: string; type?: string; data: Record<string, unknown> };

function renderedNodes(): CapturedNode[] {
  return (mocks.capturedProps?.nodes ?? []) as CapturedNode[];
}

function groupNodeId(label: string): string {
  const node = renderedNodes().find((candidate) => candidate.data.label === label);
  if (!node) throw new Error(`No group node ${label}`);
  return node.id;
}

describe("ExecutionDAG grouped view", () => {
  it("aggregates a large execution into one node per planned call", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);

    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
    expect(renderedNodes().map((node) => [node.type, node.data.label])).toEqual(
      TASK_TYPES.map((type) => ["taskGroup", type]),
    );
    expect(mocks.capturedProps?.edges).toHaveLength(3);
    expect(screen.getByRole("button", { name: /Grouped/ })).toHaveAttribute("aria-pressed", "true");
    // 1,024 tasks are past the individual view's layout cap.
    expect(screen.getByRole("button", { name: /Individual/ })).toBeDisabled();
    expect(screen.getByText("Individual view shows up to 300 tasks")).toBeTruthy();
    expect(screen.getByText("Select a group to list its tasks")).toBeTruthy();
  });

  it("draws a group node with its rolled-up status, counts, and badges", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);
    const t1 = renderedNodes().find((node) => node.data.label === "CheckT1");
    expect(t1?.data).toMatchObject({
      status: "failed",
      total: 256,
      completed: 253,
      failed: 3,
      withWarnings: 1,
    });

    const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
      string,
      (props: { data: Record<string, unknown> }) => ReactNode
    >;
    const { container } = render(<>{nodeTypes.taskGroup({ data: t1?.data ?? {} })}</>);

    const node = container.firstElementChild as HTMLElement;
    expect(node.className).toContain("border-error");
    const button = within(container).getByRole("button");
    expect(button).toHaveAccessibleName(
      /CheckT1\s*253\/256 completed\s*3 failed\s*1 with warnings/,
    );
    expect(button).toHaveAttribute("aria-expanded", "false");
  });

  it("lists a group's tasks with a status filter and pages, and previews a selected task", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);

    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));

    const panel = screen.getByRole("region", { name: "CheckT1" });
    const list = within(panel).getByRole("list", { name: "CheckT1 tasks" });
    expect(within(list).getAllByRole("button")).toHaveLength(50);
    expect(within(list).getAllByRole("button")[0]).toHaveTextContent("0-CheckT1");
    expect(within(panel).getByText("1–50 of 256")).toBeTruthy();
    expect(within(panel).getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(renderedNodes().find((node) => node.data.label === "CheckT1")?.data.isSelected).toBe(
      true,
    );

    fireEvent.click(within(panel).getByRole("button", { name: "Next page" }));
    expect(within(panel).getByText("51–100 of 256")).toBeTruthy();
    expect(within(list).getAllByRole("button")[0]).toHaveTextContent("50-CheckT1");

    fireEvent.click(within(panel).getByRole("radio", { name: "failed (3)" }));
    expect(within(panel).getByText("1–3 of 3")).toBeTruthy();
    expect(
      within(list)
        .getAllByRole("button")
        .map((row) => row.textContent),
    ).toEqual([
      expect.stringContaining("0-CheckT1"),
      expect.stringContaining("1-CheckT1"),
      expect.stringContaining("2-CheckT1"),
    ]);
    expect(within(panel).getByRole("button", { name: "Next page" })).toBeDisabled();

    fireEvent.click(within(list).getByRole("button", { name: /^1-CheckT1/ }));

    expect(screen.getByRole("complementary", { hidden: true })).toHaveAttribute(
      "aria-hidden",
      "false",
    );
    expect(screen.getByRole("heading", { level: 2, name: "CheckT1" })).toBeTruthy();
    expect(within(list).getByRole("button", { name: /^1-CheckT1/ })).toHaveAttribute(
      "aria-current",
      "true",
    );

    fireEvent.click(within(panel).getByRole("radio", { name: "All statuses" }));
    expect(within(panel).getByText("1–50 of 256")).toBeTruthy();
  });

  it("closes the preview, then the task list, on successive Escapes", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);
    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));
    const panel = screen.getByRole("region", { name: "CheckT1" });
    fireEvent.click(within(panel).getByRole("button", { name: /^1-CheckT1/ }));

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.getByRole("complementary", { hidden: true })).toHaveAttribute(
      "aria-hidden",
      "true",
    );
    expect(screen.getByRole("region", { name: "CheckT1" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "CheckT1" })).toBeNull();
  });

  it("shows every task again when the filtered status no longer has any after a refresh", () => {
    const running = qubitTasks(256).map((task) =>
      task.name.endsWith("-CheckT1") && task.status === "completed"
        ? { ...task, status: "running" }
        : task,
    );
    const { rerender } = renderWithRouter(<ExecutionDAG tasks={running} />);
    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));
    const panel = () => screen.getByRole("region", { name: "CheckT1" });
    fireEvent.click(within(panel()).getByRole("radio", { name: "running (253)" }));
    expect(within(panel()).getByText("1–50 of 253")).toBeTruthy();

    // Every running task completes in the next poll.
    rerender(<ExecutionDAG tasks={qubitTasks(256)} />);

    expect(within(panel()).queryByRole("radio", { name: /^running/ })).toBeNull();
    expect(within(panel()).getByText("1–50 of 256")).toBeTruthy();
    expect(
      within(panel())
        .getAllByRole("radio")
        .filter((radio) => (radio as HTMLInputElement).checked),
    ).toEqual([]);
  });

  it("closes the preview, the task list, then fullscreen, even when the list opened first", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);
    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    const panel = screen.getByRole("region", { name: "CheckT1" });
    fireEvent.click(within(panel).getByRole("button", { name: /^1-CheckT1/ }));
    const preview = () => screen.getByRole("complementary", { hidden: true });
    const isFullscreen = () => screen.queryByRole("button", { name: "Exit fullscreen" }) !== null;

    fireEvent.keyDown(window, { key: "Escape" });
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("region", { name: "CheckT1" })).toBeTruthy();
    expect(isFullscreen()).toBe(true);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "CheckT1" })).toBeNull();
    expect(isFullscreen()).toBe(true);

    fireEvent.keyDown(window, { key: "Escape" });
    expect(isFullscreen()).toBe(false);
  });

  it("closes the preview before a task list reopened on top of it", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);
    const openList = () => fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));
    openList();
    const panel = screen.getByRole("region", { name: "CheckT1" });
    fireEvent.click(within(panel).getByRole("button", { name: /^1-CheckT1/ }));
    fireEvent.click(within(panel).getByRole("button", { name: "Close task list" }));
    expect(screen.queryByRole("region", { name: "CheckT1" })).toBeNull();
    openList();
    const preview = () => screen.getByRole("complementary", { hidden: true });
    expect(preview()).toHaveAttribute("aria-hidden", "false");

    fireEvent.keyDown(window, { key: "Escape" });
    expect(preview()).toHaveAttribute("aria-hidden", "true");
    expect(screen.getByRole("region", { name: "CheckT1" })).toBeTruthy();

    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("region", { name: "CheckT1" })).toBeNull();
  });

  it("groups by task name when tasks carry no invocation", () => {
    const tasks = qubitTasks(30, false).map((task) => ({
      ...task,
      name: task.name.replace(/^\d+-/, ""),
    }));
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

    expect(renderedNodes().map((node) => node.data.label)).toEqual(TASK_TYPES);
  });

  it("switches between grouped and individual views below the layout cap", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(2)} />);

    // Few tasks open individually, but repeated calls offer the grouped view.
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(8);
    expect(screen.getByRole("button", { name: /Individual/ })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    fireEvent.click(screen.getByRole("button", { name: /Grouped/ }));
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
    expect(screen.getByRole("button", { name: /Grouped/ })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT2")}`));
    expect(screen.getByRole("region", { name: "CheckT2" })).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Individual/ }));
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(8);
    expect(screen.queryByRole("region", { name: "CheckT2" })).toBeNull();
    expect(screen.getByText("Select a node to preview its result")).toBeTruthy();
  });

  it("opens a mid-sized execution grouped and still allows the individual view", () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(25)} />);

    expect(screen.getAllByTestId(/^node-/)).toHaveLength(4);
    const individual = screen.getByRole("button", { name: /Individual/ });
    expect(individual).toBeEnabled();

    fireEvent.click(individual);
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(100);
  });

  it("offers no view toggle for a small execution without repeated calls", () => {
    renderWithRouter(<ExecutionDAG tasks={tasks} />);

    expect(screen.queryByRole("group", { name: "Graph view" })).toBeNull();
    expect(screen.getAllByTestId(/^node-/)).toHaveLength(2);
  });

  it("keeps the grouped view with an open task list accessible", async () => {
    renderWithRouter(<ExecutionDAG tasks={qubitTasks(256)} />);
    fireEvent.click(screen.getByTestId(`node-${groupNodeId("CheckT1")}`));
    fireEvent.click(
      within(screen.getByRole("region", { name: "CheckT1" })).getByRole("radio", {
        name: "failed (3)",
      }),
    );

    // The mocked canvas draws plain buttons; draw one real group node alongside the panel.
    const nodeTypes = mocks.capturedProps?.nodeTypes as Record<
      string,
      (props: { data: Record<string, unknown> }) => ReactNode
    >;
    const t1 = renderedNodes().find((node) => node.data.label === "CheckT1");
    render(<>{nodeTypes.taskGroup({ data: t1?.data ?? {} })}</>);

    await expectNoA11yViolations();
  });
});

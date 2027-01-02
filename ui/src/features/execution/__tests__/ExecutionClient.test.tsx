import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  EXECUTION_DETAIL_SEARCH_DEFAULTS,
  executionDetailSearchSchema,
} from "@/hooks/url-state/useExecutionDetailUrlState";
import { setActiveProjectId } from "@/lib/auth/session";
import { parseSearch } from "@/lib/router/search";
import type { ListTaskResultsParams } from "@/schemas";
import { fakeMutate } from "@/test/mutation";
import { renderAtRoute } from "@/test/router";
import { stubVisibility } from "@/test/visibility";

import { ExecutionDetailClient } from "../ExecutionClient";

import type { PlannedWorkflow } from "../usePlannedWorkflow";

import { type TaskFixture, graphOf, nodeIdOf } from "./executionGraphFixture";
import { workflowOverviewFixture } from "./workflowOverviewFixture";

const investigate = vi.fn();
const scrollCard = stubVisibility();
const cancel = vi.hoisted(() => vi.fn());
let execution: Record<string, unknown> = {};
/** Every task result of the execution; its graph and its result lists are derived from these. */
let tasks: TaskFixture[] = [];
const requests = vi.hoisted(() => ({
  execution: [] as { params: unknown; refetchInterval: unknown }[],
  graph: [] as { params: unknown; refetchInterval: unknown }[],
  lists: [] as ListTaskResultsParams[],
}));

type QueryOptions = { query: { refetchInterval?: unknown } };

vi.mock("@/client/execution/execution", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/execution/execution")>()),
  useGetExecution: (_id: string, params: unknown, options: QueryOptions) => {
    requests.execution.push({ params, refetchInterval: options.query.refetchInterval });
    return { data: { data: execution }, isLoading: false, isError: false };
  },
  useGetExecutionGraph: (_id: string, params: unknown, options: QueryOptions) => {
    requests.graph.push({ params, refetchInterval: options.query.refetchInterval });
    return { data: { data: graphOf(tasks) }, isLoading: false, isError: false };
  },
  useCancelExecution: (options?: object) => ({
    mutate: fakeMutate(cancel, options),
    isPending: false,
  }),
}));
const calibrationRun = vi.hoisted(() => ({
  /** The run the API answers with, or null while it loads. */
  answer: null as Record<string, unknown> | null,
  requests: [] as unknown[][],
}));
vi.mock("@/client/calibration-session/calibration-session", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/calibration-session/calibration-session")>()),
  useGetCalibrationSessionRun: (
    sessionId: string,
    runId: string,
    params: unknown,
    options: { query: { enabled: boolean } },
  ) => {
    if (!options.query.enabled) return { data: undefined, isLoading: false, isError: false };
    calibrationRun.requests.push([sessionId, runId, params]);
    const { answer } = calibrationRun;
    return { data: answer ? { data: answer } : undefined, isLoading: !answer, isError: false };
  },
}));
vi.mock("@/client/chip/chip", () => ({
  useGetChip: () => ({ data: undefined, isLoading: false, isError: false }),
}));
vi.mock("@/hooks/useTopologyConfig", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/hooks/useTopologyConfig")>()),
  useTopologyConfig: () => null,
}));
vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: "lab-a" }),
  useProjectOptional: () => ({ browseProjectId: "lab-a" }),
}));
vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ investigate }),
}));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/client/task-result/task-result", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/task-result/task-result")>()),
  getListTaskResultsQueryOptions: (params: ListTaskResultsParams) => ({
    queryKey: ["/task-results", params],
    queryFn: () => {
      requests.lists.push(params);
      const items = tasks
        .filter((task) => nodeIdOf(task) === params.graph_node_id)
        .slice(params.skip, (params.skip ?? 0) + (params.limit ?? 50));
      return Promise.resolve({ data: { items } });
    },
  }),
}));
type DagProps = {
  graph: unknown;
  pollInterval: unknown;
  planned?: PlannedWorkflow | null;
  selectedNodeId: string | null;
  onSelectCall: (nodeId: string | null) => void;
  selectedTarget: string | null;
  onSelectTarget: (target: string | null) => void;
  matrixQuery: string;
  onMatrixQueryChange: (query: string) => void;
  failedOnly: boolean;
  onFailedOnlyChange: (failedOnly: boolean) => void;
};
const dagProps = vi.hoisted(() => [] as DagProps[]);
const lastDag = () => dagProps[dagProps.length - 1];
vi.mock("../ExecutionDAG", () => ({
  ExecutionDAG: (props: DagProps) => {
    dagProps.push(props);
    return null;
  },
}));
vi.mock("../ExecutionAiDiagnosis", () => ({
  ExecutionAiDiagnosisPanel: ({ executionStatus }: { executionStatus?: string }) => (
    <div data-testid="ai-diagnosis-panel">{executionStatus}</div>
  ),
}));
vi.mock("../ExecutionParameterChanges", () => ({
  ExecutionParameterChanges: () => <div>parameter changes body</div>,
}));
vi.mock("@/features/execution/ExecutionTopologyView", () => ({
  ExecutionTopologyView: (props: {
    occurrenceKey: string;
    tasks: { task_id: string }[];
    plan?: { selected: ReadonlySet<string> } | null;
    selectedTarget?: string | null;
    onSelectTarget?: (id: string | null) => void;
  }) => (
    <>
      <output
        data-testid="topology-occurrence"
        data-tasks={props.tasks.length}
        data-plan={props.plan ? [...props.plan.selected].join() : undefined}
        data-target={props.selectedTarget ?? undefined}
      >
        {props.occurrenceKey}
      </output>
      <button type="button" onClick={() => props.onSelectTarget?.("3")}>
        Select Q3 on the chip
      </button>
    </>
  ),
}));

/** Opens a tab. The tab lives in the URL, which the router writes after the click returns. */
async function openTab(name: string) {
  fireEvent.click(screen.getByRole("tab", { name }));
  await waitFor(() =>
    expect(screen.getByRole("tab", { name })).toHaveAttribute("aria-selected", "true"),
  );
}

afterEach(() => {
  cleanup();
  setActiveProjectId(null);
  investigate.mockClear();
  tasks = [];
  requests.execution = [];
  requests.graph = [];
  requests.lists = [];
  dagProps.length = 0;
  calibrationRun.answer = null;
  calibrationRun.requests = [];
  vi.useRealTimers();
});

/** Renders the page as opened with `searchParams`, the Executions view it links back to. */
function render(ui: ReactElement, searchParams = "", client = new QueryClient()) {
  return renderAtRoute(<QueryClientProvider client={client}>{ui}</QueryClientProvider>, {
    url: `/execution/64Q/exec-1${searchParams ? `?${searchParams}` : ""}`,
    path: "/execution/$chipId/$executionId",
    validateSearch: executionDetailSearchSchema,
    searchDefaults: EXECUTION_DETAIL_SEARCH_DEFAULTS,
  });
}

describe("ExecutionDetailClient failure investigation", () => {
  it("shows the error log with its action and opens the floating chat", async () => {
    const log = `RuntimeError: ${"x".repeat(2_000)}`;
    execution = { name: "Daily run", status: "failed", chip_id: "64Q", message: log, task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    const body = screen.getByText(log);
    expect(body.tagName).toBe("PRE");
    expect(body.className).toContain("overflow-auto");
    expect(body.className).toContain("break-all");
    const button = screen.getByRole("button", { name: "Investigate with AI" });
    expect(screen.getByText("Error Log").parentElement).toContainElement(button);
    expect(screen.queryByRole("alert")).toBeNull();

    fireEvent.click(button);

    expect(investigate).toHaveBeenCalledWith({ executionId: "exec-1", chipId: "64Q" }, "mini");
  });

  it("offers nothing for an execution that did not fail", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(screen.queryByRole("button", { name: "Investigate with AI" })).toBeNull();
    expect(screen.getByRole("button", { name: "Copy link" })).toBeTruthy();

    await openTab("Details");
    // The read-only AI diagnosis panel decides for itself whether to offer a diagnosis.
    expect(screen.getByTestId("ai-diagnosis-panel").textContent).toBe("completed");
  });
});

describe("ExecutionDetailClient cancellation", () => {
  it("reloads the execution's list and detail once the cancellation is accepted", async () => {
    setActiveProjectId("lab-a");
    cancel.mockImplementation((_variables, { onSuccess }) => onSuccess());
    execution = {
      name: "Daily run",
      status: "running",
      chip_id: "64Q",
      task: [],
      note: { flow_run_id: "flow-1" },
    };
    const client = new QueryClient();
    const own = [
      ["browse", "lab-a", "/executions", { chip_id: "64Q" }],
      ["browse", "lab-a", "/executions/exec-1"],
      ["/executions/groups", { chip_id: "64Q" }, "lab-a"],
      ["/executions/exec-1"],
      ["browse", "lab-a", "/executions/exec-1/graph", { include_qids: false }],
    ];
    const others = [
      ["browse", "lab-b", "/executions/exec-1"],
      ["browse", "lab-a", "/executions/exec-2"],
    ];
    for (const key of [...own, ...others]) client.setQueryData(key, "cached");
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />, "", client);

    fireEvent.click(screen.getByRole("button", { name: "Cancel Execution" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: /^Cancel Execution|^Yes/ }),
    );

    expect(cancel).toHaveBeenCalledTimes(1);
    expect(own.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual(Array(5).fill(true));
    expect(others.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual([false, false]);
  });
});

describe("ExecutionDetailClient task graph", () => {
  const rabi = (qid: string, status = "completed"): TaskFixture => ({
    task_id: `rabi-${qid}`,
    qid,
    task_name: "CheckRabi",
    status,
    invocation: { step_id: "coarse", call_id: "CheckRabi" },
  });

  it("reads the execution without its tasks and draws the aggregated graph", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    tasks = [rabi("0"), rabi("1")];
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(new Set(requests.execution.map(({ params }) => JSON.stringify(params)))).toEqual(
      new Set(['{"include_tasks":false,"include_run_progress":false}']),
    );
    expect(requests.graph[0]).toEqual({ params: { include_qids: false }, refetchInterval: false });
    expect(lastDag()).toMatchObject({
      graph: graphOf(tasks),
      pollInterval: false,
      planned: null,
      selectedNodeId: null,
      selectedTarget: null,
      matrixQuery: "",
      failedOnly: false,
    });
  });

  it("polls the graph while the execution runs and sums it up from the graph", async () => {
    execution = { name: "Daily run", status: "running", chip_id: "64Q", task: [] };
    tasks = [rabi("0"), rabi("1", "running")];
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(requests.graph[0].refetchInterval).toBe(5000);
    expect(dagProps[dagProps.length - 1].pollInterval).toBe(5000);
    const summary = screen.getByText("Running").closest("[role=status]")!;
    expect(summary).toHaveTextContent("1 task done");
    expect(summary).toHaveTextContent("now CheckRabi");
  });

  it("reloads the graph and the results once the execution ends", async () => {
    execution = { name: "Daily run", status: "running", chip_id: "64Q", task: [] };
    const client = new QueryClient();
    const keys = [
      ["browse", "lab-a", "/executions/exec-1/graph", { include_qids: false }],
      ["browse", "lab-a", "/task-results", { execution_id: "exec-1" }],
      ["browse", "lab-a", "/calibration-sessions/cs-1/runs/cpr-1"],
    ];
    for (const key of keys) client.setQueryData(key, "cached");
    const invalidated = () => keys.map((key) => client.getQueryState(key)?.isInvalidated);
    const page = () => <ExecutionDetailClient chipId="64Q" executionId="exec-1" />;
    const { rerender } = await render(page(), "", client);
    expect(invalidated()).toEqual([false, false, false]);

    execution = { ...execution, status: "completed" };
    rerender(<QueryClientProvider client={client}>{page()}</QueryClientProvider>);
    expect(invalidated()).toEqual([true, true, true]);
  });

  it("reloads nothing for an execution that had already ended", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    const client = new QueryClient();
    const key = ["browse", "lab-a", "/task-results", { execution_id: "exec-1" }];
    client.setQueryData(key, "cached");
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />, "", client);

    expect(client.getQueryState(key)?.isInvalidated).toBe(false);
  });
});

describe("ExecutionDetailClient target plan", () => {
  const t1 = (step_id: string): TaskFixture => ({
    task_id: `t1-${step_id}`,
    qid: "0",
    task_name: "CheckT1",
    status: "completed",
    invocation: { step_id, call_id: "CheckT1" },
  });

  it("gives the topology the plan of the shown call's step", async () => {
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      task: [],
      note: {
        target_plan: {
          other: { selected_targets: ["7"] },
          coarse: { selected_targets: ["0", "1"], excluded: [{ target: "2", reason: "dropped" }] },
        },
      },
    };
    tasks = [t1("coarse")];
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    await openTab("Details");
    expect(screen.getByRole("heading", { name: "Target Plan" })).toBeInTheDocument();

    await openTab("Topology");
    expect(await screen.findByTestId("topology-occurrence")).toHaveAttribute("data-plan", "0,1");
  });

  it("shows neither for an execution without a recorded plan", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [], note: {} };
    tasks = [t1("coarse")];
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    await openTab("Details");
    expect(screen.queryByRole("heading", { name: "Target Plan" })).toBeNull();

    await openTab("Topology");
    expect(await screen.findByTestId("topology-occurrence")).not.toHaveAttribute("data-plan");
  });
});

describe("ExecutionDetailClient runtime telemetry", () => {
  it("does not take active tasks for workers while the execution runs", async () => {
    execution = { name: "Daily run", status: "running", chip_id: "64Q", task: [], note: {} };
    tasks = Array.from({ length: 16 }, (_, qid) => ({
      task_id: `t1-${qid}`,
      task_name: "CheckT1",
      qid: String(qid),
      status: "running",
    }));
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.getByText("· 16 active tasks", { selector: ".sr-only" })).toBeTruthy();
    await openTab("Details");
    expect(screen.getByTestId("runtime-unavailable")).toHaveTextContent(
      "Live batch and worker telemetry is unavailable while this execution runs",
    );
    expect(document.body.textContent).not.toMatch(/16 (workers|batches)/);
  });

  it("sums the segment up once it has ended", async () => {
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      task: [],
      note: { runtime: { batches_executed: 8, worker_ids: ["w-0"] } },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    await openTab("Details");
    expect(screen.getByRole("region", { name: "Segment Summary (completed)" })).toBeTruthy();
    expect(screen.queryByTestId("runtime-unavailable")).toBeNull();
  });
});

describe("ExecutionDetailClient parameter changes", () => {
  it("loads the comparison only when the user opens the Parameters tab", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(screen.queryByText("parameter changes body")).toBeNull();

    await openTab("Parameters");
    expect(screen.getByRole("heading", { name: "Parameter changes" })).toBeTruthy();
    expect(screen.getByText("parameter changes body")).toBeTruthy();

    await openTab("Flow");
    expect(screen.queryByText("parameter changes body")).toBeNull();
  });
});

describe("ExecutionDetailClient transform step", () => {
  it("shows the recorded decision instead of measurement-only panels", async () => {
    execution = {
      name: "nightly_filter_by_status",
      status: "completed",
      chip_id: "64Q",
      task: [],
      note: {
        step_kind: "transform",
        step_type: "FilterByStatus",
        transform_result: {
          kind: "filter",
          input_qids: ["0", "1"],
          output_qids: ["0"],
          excluded: [{ target: "1", reason: "step check failed" }],
          source_found: true,
        },
      },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-2" />);

    expect(screen.getByRole("heading", { name: "Step outcome" })).toBeTruthy();
    expect(screen.getByText("Kept 1 of 2 qubits")).toBeTruthy();
    expect(screen.getByText("step check failed")).toBeTruthy();
    expect(screen.queryByRole("heading", { name: "Execution Flow" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Parameter changes" })).toBeNull();
    expect(screen.queryByRole("heading", { name: "Task Topology" })).toBeNull();
    expect(screen.queryByTestId("ai-diagnosis-panel")).toBeNull();
  });
});

describe("ExecutionDetailClient agent session link", () => {
  afterEach(() => cleanup());

  it("links a measurement to its agent session graph", async () => {
    execution = {
      name: "agent:CheckRabi",
      status: "completed",
      chip_id: "64Q",
      task: [],
      agent_session: { session_id: "s-1", linked: true, action_id: "a-1", status: "active" },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.getByRole("note").textContent).toContain("One measurement of agent session");
    expect(screen.getByRole("link", { name: "Open session graph" }).getAttribute("href")).toBe(
      "/execution/64Q/sessions/s-1",
    );
  });

  it("shows the agent as the actor and the session creator as responsible", async () => {
    execution = {
      name: "agent:CheckRabi",
      status: "completed",
      chip_id: "64Q",
      username: "alice",
      task: [],
      agent_session: {
        session_id: "s-1",
        linked: true,
        action_id: "a-1",
        status: "active",
        created_by: "alice",
      },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    const actor = screen.getByText("Run by:").parentElement as HTMLElement;
    expect(actor.textContent).toBe("Run by:Agent·@alice");
    expect(screen.getByRole("note").textContent).toContain(
      "@alice created the session and is responsible for it",
    );
  });

  it("says a tag alone does not group the execution", async () => {
    execution = {
      name: "agent:CheckRabi",
      status: "completed",
      chip_id: "64Q",
      task: [],
      agent_session: { session_id: "s-old", linked: false, action_id: null, status: null },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.getByRole("note").textContent).toContain("listed as its own execution");
    expect(screen.queryByRole("link", { name: "Open session graph" })).toBeNull();
    expect(screen.queryByText("Run by:")).toBeNull();
    expect(screen.queryByText("Agent")).toBeNull();
  });

  it("shows nothing for an execution outside agent sessions", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.queryByRole("note")).toBeNull();
  });
});

describe("ExecutionDetailClient calibration session", () => {
  const member = {
    calibration_session_id: "cs-1",
    chip_id: "64Q",
    objective: "Bring up qubits",
    status: "closed",
    via: "calibration_run",
    calibration_run_id: "cpr-1",
  };

  const crumbs = () =>
    Array.from(
      screen.getByRole("navigation", { name: "Breadcrumb" }).querySelectorAll("a"),
      (link) => [link.textContent, link.getAttribute("href")],
    );

  it("places a calibration step under Execution, its session's objective, and its run", async () => {
    execution = {
      name: "Calibration step",
      status: "completed",
      chip_id: "64Q",
      task: [],
      calibration_session: member,
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(crumbs()).toEqual([
      ["Execution", "/execution?chip=64Q&project=lab-a"],
      ["Bring up qubits", "/calibration-sessions/cs-1?project=lab-a&from=executions&chip=64Q"],
      ["Run cpr-1", "/calibration-sessions/cs-1?project=lab-a&from=executions&chip=64Q#run-cpr-1"],
    ]);
  });

  it("returns to the Executions view it was opened from, through its session too", async () => {
    execution = {
      name: "Calibration step",
      status: "completed",
      chip_id: "64Q",
      task: [],
      calibration_session: member,
    };
    await render(
      <ExecutionDetailClient chipId="64Q" executionId="exec-1" />,
      "project=lab-a&date=20261120&flat=true&page=2",
    );
    const session =
      "/calibration-sessions/cs-1?project=lab-a&from=executions&chip=64Q&date=20261120&flat=true&page=2";
    expect(crumbs()).toEqual([
      ["Execution", "/execution?chip=64Q&date=20261120&flat=true&page=2&project=lab-a"],
      ["Bring up qubits", session],
      ["Run cpr-1", `${session}#run-cpr-1`],
    ]);
  });

  const step = {
    name: "Calibration step",
    status: "running",
    chip_id: "64Q",
    task: [],
    calibration_session: member,
  };

  it("shows where the execution stands in its run and links to the other segments", async () => {
    execution = step;
    calibrationRun.answer = { workflow_overview: workflowOverviewFixture() };
    await render(
      <ExecutionDetailClient chipId="64Q" executionId="exec-1" />,
      "project=lab-a&date=20261120",
    );
    expect(calibrationRun.requests[0]).toEqual(["cs-1", "cpr-1", { include_figures: false }]);
    const strip = screen.getByRole("navigation", { name: "Workflow of this run" });
    expect(strip).toHaveTextContent("Run cpr-1 · 2 of 4");
    expect(within(strip).getByRole("link", { name: /Segment 2/ })).toHaveAttribute(
      "href",
      "/execution/64Q/exec-2?project=lab-a&date=20261120",
    );
    expect(dagProps[dagProps.length - 1].planned?.overview).toEqual(workflowOverviewFixture());
    await expectNoA11yViolations();
  });

  it("shows what the filters decided in place of an empty graph when no task ran", async () => {
    execution = {
      name: "Filter step",
      status: "completed",
      chip_id: "64Q",
      task: [],
      note: {
        step_kind: "filter",
        filter_results: {
          filter_by_status: {
            condition: "status",
            source_step: "rabi",
            input_qids: ["0", "1"],
            eligible_qids: ["0"],
            excluded: [{ target: "1", reason: "CheckRabi failed" }],
          },
        },
      },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.getByRole("region", { name: "Filter results" })).toHaveTextContent(
      "1 of 2 qubits passed · 1 excluded",
    );
    expect(screen.queryByRole("tablist", { name: "Execution view" })).toBeNull();
    await expectNoA11yViolations();
  });

  it("shows the page without the run's workflow when none is stored", async () => {
    execution = step;
    calibrationRun.answer = { workflow_overview: null };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.queryByRole("navigation", { name: "Workflow of this run" })).toBeNull();
    expect(dagProps[dagProps.length - 1].planned).toBeNull();
    expect(crumbs()).toHaveLength(3);
  });

  it("asks for no run of an agent session's execution", async () => {
    execution = { ...step, calibration_session: { ...member, via: "agent_session" } };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(calibrationRun.requests).toEqual([]);
  });

  it("ignores an invalid view in its URL", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(
      <ExecutionDetailClient chipId="64Q" executionId="exec-1" />,
      "date=tomorrow&flat=no&page=0&status=closed",
    );
    expect(crumbs()).toEqual([["Execution", "/execution?chip=64Q&project=lab-a"]]);
  });

  it("places an agent session's execution under its session without a run", async () => {
    execution = {
      name: "Agent step",
      status: "completed",
      chip_id: "64Q",
      task: [],
      calibration_session: {
        ...member,
        via: "agent_session",
        calibration_run_id: undefined,
        agent_session_id: "as-1",
      },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(crumbs().map(([label]) => label)).toEqual(["Execution", "Bring up qubits"]);
  });

  it("places a standalone execution directly under Execution on its chip", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(crumbs()).toEqual([["Execution", "/execution?chip=64Q&project=lab-a"]]);
  });

  it("links a manual calibration step back to its calibration session, without an agent label", async () => {
    execution = {
      name: "Calibration step",
      status: "completed",
      chip_id: "64Q",
      username: "carol",
      task: [],
      calibration_session: member,
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    await openTab("Details");
    const note = screen.getByTestId("execution-calibration-notice");
    expect(note.textContent).toContain("Bring up qubits (closed)");
    expect(
      screen.getByRole("link", { name: "Open calibration session" }).getAttribute("href"),
    ).toBe("/calibration-sessions/cs-1?project=lab-a&from=executions&chip=64Q");
    expect(screen.queryByText("Agent")).toBeNull();
    expect(screen.queryByTestId("reported-origin-badge")).toBeNull();
  });

  it("hides the run workflow strip when a run has only one segment", async () => {
    const overview = workflowOverviewFixture();
    execution = step;
    calibrationRun.answer = {
      workflow_overview: { ...overview, segments: overview.segments.slice(0, 1) },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.queryByRole("navigation", { name: "Workflow of this run" })).toBeNull();
  });

  it("keeps the recorded user and marks a reported agent tool origin as reported", async () => {
    execution = {
      name: "Calibration step",
      status: "completed",
      chip_id: "64Q",
      username: "carol",
      task: [],
      reported_origin: { source: "agent_tool", tool: "qdash_run_calibration", client: "pi-qdash" },
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    expect(screen.getByText("@carol")).toBeTruthy();
    expect(screen.getByTestId("reported-origin-badge").textContent).toBe("Agent tool, reported");
    expect(screen.queryByText("Agent")).toBeNull();
    expect(screen.queryByRole("link", { name: "Open calibration session" })).toBeNull();
  });
});

describe("ExecutionDetailClient duration", () => {
  it("counts up while the execution runs without a recorded duration", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
    execution = {
      name: "Daily run",
      status: "running",
      chip_id: "64Q",
      start_at: "2026-12-06T00:00:00Z",
      task: [],
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    const trigger = screen.getByText("Duration:").parentElement!;
    const duration = screen.getByText("Duration:").nextElementSibling;
    expect(duration).toHaveTextContent("0:02:15");
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(duration).toHaveTextContent("0:02:16");

    act(() => {
      trigger.focus();
    });
    expect(screen.getByRole("tooltip")).toHaveTextContent("2 minutes, 16 seconds");
  });

  it("shows the recorded duration of a finished execution", async () => {
    vi.useFakeTimers();
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      start_at: "2026-12-06T00:00:00",
      end_at: "2026-12-06T00:05:00Z",
      elapsed_time: "0:05:00",
      task: [],
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    const trigger = screen.getByText("Duration:").parentElement!;
    expect(screen.getByText("Duration:").nextElementSibling).toHaveTextContent("0:05:00");
    expect(vi.getTimerCount()).toBe(0);
    act(() => {
      trigger.focus();
    });
    expect(screen.getByRole("tooltip")).toHaveTextContent("5 minutes");
  });
});

describe("ExecutionDetailClient explorer state", () => {
  const run = (task_id: string, task_name: string, qid: string): TaskFixture => ({
    task_id,
    task_name,
    qid,
    status: "completed",
  });
  const page = () => <ExecutionDetailClient chipId="64Q" executionId="exec-1" />;
  const lastUrl = (updates: { searchStr: string; history: string }[]) =>
    updates[updates.length - 1];

  it("opens the tab named in the URL and writes the tab it is switched to, without a history entry", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    const { urlUpdates } = await render(page(), "tab=parameters");
    expect(screen.getByRole("tab", { name: "Parameters" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByText("parameter changes body")).toBeTruthy();

    await openTab("Details");
    expect(lastUrl(urlUpdates)).toEqual({ searchStr: "?tab=details", history: "replace" });

    // The first tab is the default, which the URL leaves out.
    await openTab("Flow");
    expect(lastUrl(urlUpdates)).toEqual({ searchStr: "", history: "replace" });
  });

  it("shares the call and target picked on the Flow tab with the Topology tab, and back", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    tasks = [
      run("t1-q0", "CheckT1", "0"),
      run("t1-q1", "CheckT1", "1"),
      run("rabi", "CheckRabi", "1"),
    ];
    const rabiNode = nodeIdOf(tasks[2]);
    const { urlUpdates } = await render(page());

    act(() => lastDag().onSelectCall(rabiNode));
    await waitFor(() => expect(lastDag().selectedNodeId).toBe(rabiNode));
    act(() => lastDag().onSelectTarget("1"));
    await waitFor(() => expect(lastDag().selectedTarget).toBe("1"));
    expect(lastUrl(urlUpdates).history).toBe("replace");
    expect(parseSearch(lastUrl(urlUpdates).searchStr)).toEqual({ call: rabiNode, target: "1" });

    await openTab("Topology");
    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckRabi");
    expect(await screen.findByTestId("topology-occurrence")).toHaveAttribute("data-target", "1");

    // A qubit picked on the chip and another call come back to the graph.
    fireEvent.click(screen.getByRole("button", { name: "Select Q3 on the chip" }));
    await waitFor(() =>
      expect(screen.getByTestId("topology-occurrence")).toHaveAttribute("data-target", "3"),
    );
    fireEvent.click(screen.getByRole("button", { name: "Show options" }));
    fireEvent.click(screen.getByRole("option", { name: "CheckT1" }));
    await waitFor(() =>
      expect(parseSearch(lastUrl(urlUpdates).searchStr)).toEqual({
        tab: "topology",
        call: nodeIdOf(tasks[0]),
        target: "3",
      }),
    );

    await openTab("Flow");
    expect(lastDag()).toMatchObject({ selectedNodeId: nodeIdOf(tasks[0]), selectedTarget: "3" });
  });

  it("opens the Topology tab on couplings when the shared target is a coupling", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    tasks = [run("t1-q0", "CheckT1", "0"), run("cr", "CheckCrossResonance", "0-1")];
    await render(page(), "tab=topology&target=0-1");

    expect(screen.getByRole("tab", { name: "Coupling" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckCrossResonance");
    expect(await screen.findByTestId("topology-occurrence")).toHaveAttribute("data-target", "0-1");
  });

  it("restores the matrix filter from the URL and writes what the graph filters on", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    tasks = [run("t1-q0", "CheckT1", "0"), run("t1-q1", "CheckT1", "1")];
    const { urlUpdates } = await render(page(), "q=mux0&failed=1");
    expect(lastDag()).toMatchObject({ matrixQuery: "mux0", failedOnly: true });

    act(() => lastDag().onMatrixQueryChange("0-7"));
    await waitFor(() => expect(lastDag().matrixQuery).toBe("0-7"));
    act(() => lastDag().onFailedOnlyChange(false));
    await waitFor(() => expect(lastDag().failedOnly).toBe(false));
    expect(lastUrl(urlUpdates)).toEqual({ searchStr: "?q=0-7", history: "replace" });
  });
});

describe("ExecutionDetailClient task topology filter", () => {
  const run = (
    task_id: string,
    task_name: string,
    qid: string,
    invocation?: TaskFixture["invocation"],
  ): TaskFixture => ({ task_id, task_name, qid, status: "completed", invocation });

  async function renderPage() {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    await openTab("Topology");
    return screen.findByTestId("topology-occurrence");
  }

  function openOptions(label: string) {
    const field = screen
      .getByLabelText<HTMLInputElement>(label)
      .closest<HTMLElement>(".form-control")!;
    fireEvent.click(within(field).getByRole("button", { name: "Show options" }));
    return screen.getAllByRole("option").map((option) => option.textContent);
  }

  it("lists the graph's calls and reads only the results of the selected one", async () => {
    tasks = [
      run("t1-q0", "CheckT1", "0"),
      run("t1-q1", "CheckT1", "1"),
      run("rabi-q0", "CheckRabi", "0"),
      run("cr", "CheckCrossResonance", "0-1"),
    ];
    await renderPage();

    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckT1");
    expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("2 one-qubit tasks");
    expect(screen.queryByLabelText("Run")).toBeNull();
    expect(requests.lists).toEqual([
      {
        execution_id: "exec-1",
        graph_node_id: '["task",null,"CheckT1"]',
        sort_order: "asc",
        skip: 0,
        limit: 500,
        include_counts: false,
      },
    ]);
    await expectNoA11yViolations();

    expect(openOptions("Task Name")).toEqual(["CheckT1", "CheckRabi"]);
    fireEvent.click(screen.getByRole("option", { name: "CheckRabi" }));

    await waitFor(() =>
      expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("1 one-qubit tasks"),
    );
    expect(requests.lists.map(({ graph_node_id }) => graph_node_id)).toEqual([
      '["task",null,"CheckT1"]',
      '["task",null,"CheckRabi"]',
    ]);
  });

  it("reads every page of a call with more results than one request returns", async () => {
    tasks = Array.from({ length: 1024 }, (_, qid) => run(`t1-${qid}`, "CheckT1", String(qid)));
    const view = await renderPage();

    expect(requests.lists.map(({ skip }) => skip)).toEqual([0, 500, 1000]);
    expect(view.dataset.tasks).toBe("1024");
  });

  it("reads no results until the card is on screen, and keeps them once it is not", async () => {
    tasks = [run("t1-q0", "CheckT1", "0")];
    execution = { name: "Daily run", status: "running", chip_id: "64Q", task: [] };
    scrollCard(false);
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);
    await openTab("Topology");
    expect(screen.getByRole("heading", { name: "Task Topology" })).toBeTruthy();
    expect(screen.queryByTestId("topology-occurrence")).toBeNull();
    expect(requests.lists).toEqual([]);

    scrollCard(true);
    expect((await screen.findByTestId("topology-occurrence")).dataset.tasks).toBe("1");
    expect(requests.lists).toHaveLength(1);

    vi.useFakeTimers();
    scrollCard(false);
    await act(() => vi.advanceTimersByTimeAsync(20_000));
    expect(requests.lists).toHaveLength(1);
    expect(screen.getByTestId("topology-occurrence").dataset.tasks).toBe("1");

    scrollCard(true);
    await act(() => vi.advanceTimersByTimeAsync(5_000));
    expect(requests.lists.length).toBeGreaterThan(1);
    vi.useRealTimers();
  });

  it("draws one run at a time of a call that repeated on a target", async () => {
    tasks = [
      run("t1-q0", "CheckT1", "0"),
      run("t1-q1", "CheckT1", "1"),
      run("t1-q0-again", "CheckT1", "0"),
    ];
    const view = await renderPage();
    expect(view.textContent).toBe(JSON.stringify(["CheckT1", null, null, 1]));
    expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("2 one-qubit tasks");

    await expectNoA11yViolations();

    expect(openOptions("Run")).toEqual(["Run 1", "Run 2"]);
    fireEvent.click(screen.getByRole("option", { name: "Run 2" }));

    expect(screen.getByTestId("topology-occurrence").textContent).toBe(
      JSON.stringify(["CheckT1", null, null, 2]),
    );
    expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("1 one-qubit tasks");
  });

  it("names planned calls and resets to the first coupling call on switching", async () => {
    tasks = [
      run("pre", "CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
      run("post", "CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
      run("cr-01", "CheckCrossResonance", "0-1"),
      run("cr-10", "CheckCrossResonance", "1-0"),
    ];
    await renderPage();

    expect(openOptions("Task Name")).toEqual(["CheckT1 (pre_check)", "CheckT1 (post_check)"]);
    fireEvent.click(screen.getByRole("option", { name: "CheckT1 (post_check)" }));
    await waitFor(() =>
      expect(screen.getByTestId("topology-occurrence").textContent).toBe(
        JSON.stringify(["CheckT1", "post_check", "CheckT1", 1]),
      ),
    );

    fireEvent.click(screen.getByRole("tab", { name: "Coupling" }));

    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckCrossResonance");
    // Both directions of the coupling ran in the same pass, so they are one occurrence.
    await waitFor(() =>
      expect(screen.getByText(/coupling tasks shown/).textContent).toContain("2 coupling tasks"),
    );
  });
});

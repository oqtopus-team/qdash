import { act, cleanup, fireEvent, screen, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  EXECUTION_DETAIL_SEARCH_DEFAULTS,
  executionDetailSearchSchema,
} from "@/hooks/url-state/useExecutionDetailUrlState";
import { setActiveProjectId } from "@/lib/auth/session";
import { fakeMutate } from "@/test/mutation";
import { renderAtRoute } from "@/test/router";

import { ExecutionDetailClient } from "../ExecutionClient";

const investigate = vi.fn();
const cancel = vi.hoisted(() => vi.fn());
let execution: Record<string, unknown> = {};

vi.mock("@/client/execution/execution", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/client/execution/execution")>()),
  useGetExecution: () => ({ data: { data: execution }, isLoading: false, isError: false }),
  useCancelExecution: (options?: object) => ({
    mutate: fakeMutate(cancel, options),
    isPending: false,
  }),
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
const dagTasks = vi.hoisted(() => [] as unknown[][]);
vi.mock("../ExecutionDAG", () => ({
  ExecutionDAG: ({ tasks }: { tasks: unknown[] }) => {
    dagTasks.push(tasks);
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
  ExecutionTopologyView: ({ occurrenceKey }: { occurrenceKey: string }) => (
    <output data-testid="topology-occurrence">{occurrenceKey}</output>
  ),
}));

afterEach(() => {
  cleanup();
  setActiveProjectId(null);
  investigate.mockClear();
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

    // The read-only AI diagnosis panel decides for itself whether to offer a diagnosis.
    expect(screen.getByTestId("ai-diagnosis-panel").textContent).toBe("completed");

    expect(screen.queryByRole("button", { name: "Investigate with AI" })).toBeNull();
    expect(screen.getByRole("button", { name: "Copy link" })).toBeTruthy();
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
    expect(own.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual(Array(4).fill(true));
    expect(others.map((key) => client.getQueryState(key)?.isInvalidated)).toEqual([false, false]);
  });
});

describe("ExecutionDetailClient task graph", () => {
  it("hands the graph each run's call and target-free name, so runs of a call group together", async () => {
    dagTasks.length = 0;
    const invocation = { step_id: "coarse", call_id: "CheckRabi" };
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      task: ["0", "1"].map((qid) => ({
        task_id: `rabi-${qid}`,
        qid,
        name: "CheckRabi",
        status: "completed",
        invocation,
      })),
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(dagTasks[dagTasks.length - 1]).toEqual([
      expect.objectContaining({ name: "0-CheckRabi", group_name: "CheckRabi", invocation }),
      expect.objectContaining({ name: "1-CheckRabi", group_name: "CheckRabi", invocation }),
    ]);
  });
});

describe("ExecutionDetailClient parameter changes", () => {
  it("starts collapsed and loads the comparison only when the user expands it", async () => {
    execution = { name: "Daily run", status: "completed", chip_id: "64Q", task: [] };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    const heading = screen.getByRole("heading", { name: "Parameter changes" });
    const details = heading.closest("details")!;
    expect(details.open).toBe(false);
    expect(screen.queryByText("parameter changes body")).toBeNull();

    fireEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(true);
    expect(screen.getByText("parameter changes body")).toBeTruthy();

    fireEvent.click(details.querySelector("summary")!);
    expect(details.open).toBe(false);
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
    const note = screen.getByTestId("execution-calibration-notice");
    expect(note.textContent).toContain("Bring up qubits (closed)");
    expect(
      screen.getByRole("link", { name: "Open calibration session" }).getAttribute("href"),
    ).toBe("/calibration-sessions/cs-1?project=lab-a&from=executions&chip=64Q");
    expect(screen.queryByText("Agent")).toBeNull();
    expect(screen.queryByTestId("reported-origin-badge")).toBeNull();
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

describe("ExecutionDetailClient task topology filter", () => {
  const run = (taskId: string, name: string, qid: string, invocation?: object) => ({
    task_id: taskId,
    name,
    qid,
    status: "completed",
    invocation,
  });

  function openTaskOptions() {
    fireEvent.click(screen.getByRole("button", { name: "Show options" }));
    return screen.getAllByRole("option").map((option) => option.textContent);
  }

  it("lists a repeated task once per occurrence and shows only the selected one", async () => {
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      task: [
        run("t1-q0", "CheckT1", "0"),
        run("t1-q1", "CheckT1", "1"),
        run("rabi-q0", "CheckRabi", "0"),
        run("t1-q0-again", "CheckT1", "0"),
        run("cr", "CheckCrossResonance", "0-1"),
      ],
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckT1 (#1)");
    await expectNoA11yViolations();
    expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("2 one-qubit tasks");
    expect(screen.getByTestId("topology-occurrence").textContent).toBe(
      JSON.stringify(["CheckT1", null, null, 1]),
    );

    expect(openTaskOptions()).toEqual(["CheckT1 (#1)", "CheckRabi", "CheckT1 (#2)"]);
    fireEvent.click(screen.getByRole("option", { name: "CheckT1 (#2)" }));

    expect(screen.getByText(/one-qubit tasks shown/).textContent).toContain("1 one-qubit tasks");
    expect(screen.getByTestId("topology-occurrence").textContent).toBe(
      JSON.stringify(["CheckT1", null, null, 2]),
    );
  });

  it("names planned calls and resets to the first coupling occurrence on switching", async () => {
    execution = {
      name: "Daily run",
      status: "completed",
      chip_id: "64Q",
      task: [
        run("pre", "CheckT1", "0", { step_id: "pre_check", call_id: "CheckT1" }),
        run("post", "CheckT1", "0", { step_id: "post_check", call_id: "CheckT1" }),
        run("cr-01", "CheckCrossResonance", "0-1"),
        run("cr-10", "CheckCrossResonance", "1-0"),
      ],
    };
    await render(<ExecutionDetailClient chipId="64Q" executionId="exec-1" />);

    expect(openTaskOptions()).toEqual(["CheckT1 (pre_check)", "CheckT1 (post_check)"]);
    fireEvent.click(screen.getByRole("option", { name: "CheckT1 (post_check)" }));
    expect(screen.getByTestId("topology-occurrence").textContent).toBe(
      JSON.stringify(["CheckT1", "post_check", "CheckT1", 1]),
    );

    fireEvent.click(screen.getByRole("tab", { name: "Coupling" }));

    expect(screen.getByLabelText<HTMLInputElement>("Task Name").value).toBe("CheckCrossResonance");
    // Both directions of the coupling ran in the same pass, so they are one occurrence.
    expect(screen.getByText(/coupling tasks shown/).textContent).toContain("2 coupling tasks");
  });
});

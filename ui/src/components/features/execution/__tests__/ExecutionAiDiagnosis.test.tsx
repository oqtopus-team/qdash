import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionTriageResponse, ExecutionTriagesResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { DiagnoseTaskWithAi } from "../DiagnoseTaskWithAi";
import { DiagnosisBody, ExecutionAiDiagnosisPanel } from "../ExecutionAiDiagnosis";

const mocks = vi.hoisted(() => ({
  agentEnabled: true,
  triages: undefined as ExecutionTriagesResponse | undefined,
  mutate: vi.fn(),
  openMiniChatForSession: vi.fn(),
  refetchInterval: undefined as
    | ((query: { state: { data?: { data: ExecutionTriagesResponse } } }) => number | false)
    | undefined,
  enabled: undefined as boolean | undefined,
}));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({
    data: {
      data: {
        enabled: mocks.agentEnabled,
        chat_models: [{ provider: "openai-compatible-chat", name: "qwen" }],
      },
    },
    isError: false,
  }),
}));
vi.mock("@/client/execution/execution", () => ({
  getGetExecutionTriageQueryKey: (executionId: string) => [`/executions/${executionId}/triage`],
  useGetExecutionTriage: (
    _executionId: string,
    options: { query: { enabled: boolean; refetchInterval: typeof mocks.refetchInterval } },
  ) => {
    mocks.refetchInterval = options.query.refetchInterval;
    mocks.enabled = options.query.enabled;
    return { data: mocks.triages ? { data: mocks.triages } : undefined };
  },
  useTriageExecution: () => ({ mutate: mocks.mutate, isPending: false }),
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: "owner" }) }));
vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ openMiniChatForSession: mocks.openMiniChatForSession }),
}));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("next/link", () => ({
  default: ({
    children,
    href,
    className,
    ...rest
  }: {
    children: ReactNode;
    href: string;
    className?: string;
    "aria-label"?: string;
  }) => (
    <a href={href} className={className} aria-label={rest["aria-label"]}>
      {children}
    </a>
  ),
}));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path, qid }: { path: string[]; qid: string }) => (
    <span role="img" aria-label={`Figure of ${qid}`} data-src={path[0]} data-count={path.length} />
  ),
}));
vi.mock("@/components/ui/MarkdownContent", () => ({
  MarkdownContent: ({ content }: { content: string }) => <div>{content}</div>,
}));

function triage(override: Partial<ExecutionTriageResponse> = {}): ExecutionTriageResponse {
  return {
    evaluation_id: "etr_1",
    project_id: "lab-a",
    execution_id: "exec-1",
    execution_name: "bringup",
    chip_id: "64Q",
    qid: null,
    task_id: null,
    mode: "triage_only",
    status: "completed",
    flagged_count: 2,
    flagged_qids: ["12", "14"],
    flagged_task_ids: ["spec-12", "drag-14"],
    summary: "## Triage Summary\n\n| Qubit | Classification |",
    chat_session_id: "triage-exec-1-abc",
    triggered_by: "owner",
    error: null,
    requested_at: "2026-12-07T09:00:00Z",
    ...override,
  };
}

function wrap(ui: ReactNode) {
  const client = new QueryClient();
  return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

beforeEach(() => {
  mocks.agentEnabled = true;
  mocks.triages = { execution_id: "exec-1", latest: null, evaluations: [] };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ExecutionAiDiagnosisPanel", () => {
  it("offers a read-only diagnosis of an ended execution through the request modal", async () => {
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByRole("heading", { name: "AI Diagnosis" })).toBeTruthy();
    expect(screen.getByText("Read-only")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "AI Diagnosis" }));

    expect(mocks.mutate).not.toHaveBeenCalled();
    const dialog = screen.getByRole("dialog", { name: "Request AI diagnosis" });
    expect(within(dialog).getByTestId("request-summary").textContent).toContain("Whole execution");
    await expectNoA11yViolations();
    fireEvent.click(within(dialog).getByRole("button", { name: "Start diagnosis" }));

    expect(mocks.mutate).toHaveBeenCalledWith(
      {
        executionId: "exec-1",
        data: {
          include_provenance: true,
          chat_model: { provider: "openai-compatible-chat", name: "qwen" },
        },
      },
      expect.any(Object),
    );
  });

  it("names the model and thinking level the diagnosis ran with", () => {
    const recorded = triage({
      model: "openai-compatible-evaluation/nvidia/Ising",
      thinking: "low",
    });
    mocks.triages = { execution_id: "exec-1", latest: recorded, evaluations: [recorded] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    const meta = screen.getByTestId("diagnosis-model");
    expect(meta.textContent).toBe("nvidia/Ising · thinking low");
    expect(screen.getByTestId("diagnosis-meta-model").getAttribute("title")).toBe(
      "Agent model: openai-compatible-evaluation/nvidia/Ising",
    );
  });

  it("names the evaluation model the diagnosis judged figures with", () => {
    const recorded = triage({ model: "openai/gpt-6", evaluation_model: "google/gemini-4-pro" });
    mocks.triages = { execution_id: "exec-1", latest: recorded, evaluations: [recorded] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    const meta = screen.getByTestId("diagnosis-model");
    expect(meta.textContent).toBe("gpt-6 · eval gemini-4-pro");
    expect(screen.getByTestId("diagnosis-meta-eval").getAttribute("title")).toBe(
      "Evaluation model: google/gemini-4-pro",
    );
  });

  it("names whether provenance was read, how long the turn ran, and its tokens", () => {
    const recorded = triage({
      model: "openai/gpt-6",
      include_provenance: false,
      duration_ms: 72_400,
      usage: {
        input_tokens: 12_000,
        output_tokens: 2_400,
        cache_read_tokens: 4_000,
        total_tokens: 18_400,
        cost_usd: 0.0815,
      },
    });
    mocks.triages = { execution_id: "exec-1", latest: recorded, evaluations: [recorded] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByTestId("diagnosis-model").textContent).toBe(
      "gpt-6 · Provenance: Off · 1m 12s · 18.4k tokens",
    );
    expect(screen.getByTestId("diagnosis-meta-usage").getAttribute("title")).toBe(
      "Input: 16,000 (12,000 uncached, 4,000 cache read)\nOutput: 2,400\nTotal: 18,400\nCost: $0.08",
    );
  });

  it.each([
    ["the Agent is off", false, "failed"],
    ["the execution still runs", true, "running"],
  ])("renders nothing without a diagnosis when %s", (_case, enabled, status) => {
    mocks.agentEnabled = enabled;
    const { container } = wrap(
      <ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus={status} />,
    );

    expect(container.firstChild).toBeNull();
  });

  it("shows the newest diagnosis compactly, with its flagged qubits, report, and chat", async () => {
    const cited = triage({
      include_provenance: true,
      evidence_tasks: [
        { task_id: "drag-14", task_name: "CreateDRAGPIPulse", qid: "14", status: "failed" },
      ],
    });
    mocks.triages = { execution_id: "exec-1", latest: cited, evaluations: [cited] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByText("Completed")).toBeTruthy();
    expect(screen.getByText("12")).toBeTruthy();
    expect(screen.getByText("14")).toBeTruthy();
    expect(screen.getByTestId("diagnosis-meta-provenance").textContent).toBe("Provenance: On");
    // The report and its cited figures stay on the report page.
    expect(screen.queryByText(/## Triage Summary/)).toBeNull();
    expect(screen.queryByRole("list", { name: "Cited tasks and figures" })).toBeNull();
    expect(screen.getByRole("link", { name: "Open report" }).getAttribute("href")).toBe(
      "/evaluations/executions/etr_1",
    );
    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    expect(mocks.openMiniChatForSession).toHaveBeenCalledWith("triage-exec-1-abc");
    expect(screen.getByRole("button", { name: "Diagnose again" })).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("keeps a diagnosis that is still running from being started again, and polls it", () => {
    const running = triage({ status: "running", summary: null });
    mocks.triages = { execution_id: "exec-1", latest: running, evaluations: [running] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByText("Diagnosing")).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Diagnose|AI Diagnosis/ })).toBeNull();
    expect(mocks.refetchInterval?.({ state: { data: { data: mocks.triages } } })).toBe(3_000);
    const settled = { ...mocks.triages, latest: triage(), evaluations: [triage()] };
    expect(mocks.refetchInterval?.({ state: { data: { data: settled } } })).toBe(false);
  });

  it("names whose chat it is when another user started the diagnosis", () => {
    const theirs = triage({ triggered_by: "colleague", status: "failed", error: "boom" });
    mocks.triages = { execution_id: "exec-1", latest: theirs, evaluations: [theirs] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="completed" />);

    expect(screen.getByText("Chat of colleague")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Open chat" })).toBeNull();
    expect(screen.getByText("Failed")).toBeTruthy();
    expect(screen.getByText("boom")).toBeTruthy();
  });
});

describe("DiagnoseTaskWithAi", () => {
  it("renders nothing and reads nothing for a result with nothing to diagnose", () => {
    const { container } = wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        executionStatus="completed"
        flagged={false}
      />,
    );

    expect(container.firstChild).toBeNull();
    expect(mocks.enabled).toBe(false);
  });

  it("diagnoses one task result of the execution through the request modal", async () => {
    wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        taskName="CheckQubitSpectroscopy"
        executionStatus="completed"
        flagged
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Diagnose with AI" }));

    const dialog = screen.getByRole("dialog", { name: "Request AI diagnosis" });
    expect(within(dialog).getByTestId("request-summary").textContent).toContain(
      "CheckQubitSpectroscopy · 12",
    );
    await expectNoA11yViolations();
    fireEvent.click(within(dialog).getByRole("button", { name: "Start diagnosis" }));

    expect(mocks.mutate).toHaveBeenCalledWith(
      {
        executionId: "exec-1",
        data: {
          include_provenance: true,
          qid: "12",
          task_id: "spec-12",
          chat_model: { provider: "openai-compatible-chat", name: "qwen" },
        },
      },
      expect.any(Object),
    );
  });

  it("shows the newest diagnosis of exactly this result", () => {
    const pending = triage({
      qid: "12",
      task_id: "spec-12",
      status: "pending",
      summary: null,
      model: "openai/gpt-6",
      evaluation_model: "google/gemini-4-pro",
    });
    const whole = triage({ evaluation_id: "etr_0" });
    mocks.triages = { execution_id: "exec-1", latest: whole, evaluations: [pending, whole] };
    wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        executionStatus="completed"
        flagged
      />,
    );

    expect(screen.getByText("Pending")).toBeTruthy();
    expect(screen.getByTestId("diagnosis-model").textContent).toBe("gpt-6 · eval gemini-4-pro");
    expect(
      (screen.getByRole("button", { name: "Diagnose again" }) as HTMLButtonElement).disabled,
    ).toBe(true);
  });

  it.each(["running", "scheduled", "cancelling"])(
    "offers nothing for a failed result while the execution is %s",
    (status) => {
      const { container } = wrap(
        <DiagnoseTaskWithAi
          executionId="exec-1"
          qid="12"
          taskId="spec-12"
          executionStatus={status}
          flagged
        />,
      );

      expect(container.firstChild).toBeNull();
      expect(mocks.enabled).toBe(false);
    },
  );

  it.each(["completed", "failed", "cancelled"])(
    "offers a diagnosis of a failed result once the execution is %s",
    (status) => {
      wrap(
        <DiagnoseTaskWithAi
          executionId="exec-1"
          qid="12"
          taskId="spec-12"
          executionStatus={status}
          flagged
        />,
      );

      expect(screen.getByRole("button", { name: "Diagnose with AI" })).toBeTruthy();
      expect(mocks.enabled).toBe(true);
    },
  );

  it("renders nothing while the Agent is off", () => {
    mocks.agentEnabled = false;
    const { container } = wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        executionStatus="completed"
        flagged
      />,
    );

    expect(container.firstChild).toBeNull();
  });
});

describe("DiagnosisBody", () => {
  const cited = triage({
    summary: "## Triage Summary\n\n| 12 |\n\n## Detailed Findings\n\n### Qubit 12\n\nwhy",
    evidence_tasks: [
      {
        task_id: "chevron-12",
        task_name: "CheckAdaptiveChevron",
        qid: "12",
        status: "failed",
        figure_path: ["/fig/chevron-12.png", "/fig/chevron-12-b.png"],
      },
      { task_id: "drag-14", task_name: "CreateDRAGPIPulse", qid: "14", status: "failed" },
    ],
  });

  it("shows the cited tasks with their figures and the full report", async () => {
    const onSelectTask = vi.fn();
    wrap(<DiagnosisBody triage={cited} onSelectTask={onSelectTask} />);

    const [chevron, drag] = within(
      screen.getByRole("list", { name: "Cited tasks and figures" }),
    ).getAllByRole("listitem");
    expect(within(chevron).getByText("CheckAdaptiveChevron")).toBeTruthy();
    expect(within(chevron).getByText("12")).toBeTruthy();
    expect(within(chevron).getByText("failed")).toBeTruthy();
    const figure = within(chevron).getByRole("img", { name: "Figure of 12" });
    expect(figure.getAttribute("data-src")).toBe("/fig/chevron-12.png");
    expect(figure.getAttribute("data-count")).toBe("2");
    expect(within(drag).getByText("No figure")).toBeTruthy();
    expect(screen.getByText(/## Detailed Findings/)).toBeTruthy();

    fireEvent.click(within(chevron).getByRole("button", { name: "chevron-12" }));
    expect(onSelectTask).toHaveBeenCalledWith("chevron-12");
    await expectNoA11yViolations();
  });

  it("links task IDs to their result pages when no task opens in place", () => {
    wrap(<DiagnosisBody triage={cited} />);

    expect(screen.queryByRole("button", { name: "chevron-12" })).toBeNull();
    expect(screen.getByRole("link", { name: "chevron-12" }).getAttribute("href")).toBe(
      "/task-results/chevron-12",
    );
  });

  it("links each cited task to its task.md", async () => {
    wrap(<DiagnosisBody triage={cited} />);

    expect(
      screen.getByRole("link", { name: "task.md of CheckAdaptiveChevron" }).getAttribute("href"),
    ).toBe("/knowledge/CheckAdaptiveChevron");
    expect(
      screen.getByRole("link", { name: "task.md of CreateDRAGPIPulse" }).getAttribute("href"),
    ).toBe("/knowledge/CreateDRAGPIPulse");
    await expectNoA11yViolations();
  });
});

describe("Diagnosis reports", () => {
  it("links the newest diagnosis to its report and lists every diagnosis", async () => {
    const newest = triage({ evaluation_id: "etr_3", model: "openai/gpt-6-sol" });
    const scoped = triage({
      evaluation_id: "etr_2",
      qid: "12",
      model: "openai/gpt-6-astra",
      evaluation_model: "google/gemini-4-pro",
    });
    const older = triage({ evaluation_id: "etr_1", model: "anthropic/claude-opus-5-5" });
    mocks.triages = {
      execution_id: "exec-1",
      latest: newest,
      evaluations: [newest, scoped, older],
    };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    const panel = screen.getByTestId("execution-ai-diagnosis");
    expect(
      within(panel).getAllByRole("link", { name: "Open report" })[0].getAttribute("href"),
    ).toBe("/evaluations/executions/etr_3");
    expect(screen.getByText("All diagnoses (3)")).toBeTruthy();
    const history = screen.getByRole("list", { name: "All diagnoses of this execution" });
    const rows = within(history).getAllByRole("listitem");
    expect(rows).toHaveLength(3);
    expect(within(rows[1]).getByText("Qubit 12")).toBeTruthy();
    expect(within(rows[1]).getByTestId("diagnosis-model").textContent).toBe(
      "gpt-6-astra · eval gemini-4-pro",
    );
    expect(
      within(rows[2]).getByRole("link", { name: "Open report etr_1" }).getAttribute("href"),
    ).toBe("/evaluations/executions/etr_1");
    await expectNoA11yViolations();
  });

  it("lists no history for a single diagnosis", () => {
    mocks.triages = { execution_id: "exec-1", latest: triage(), evaluations: [triage()] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.queryByText(/All diagnoses/)).toBeNull();
  });

  it("links a task result's diagnosis to its report", () => {
    const scoped = triage({ evaluation_id: "etr_9", qid: "12", task_id: "spec-12" });
    mocks.triages = { execution_id: "exec-1", latest: null, evaluations: [scoped] };
    wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        executionStatus="completed"
        flagged
      />,
    );

    expect(screen.getByRole("link", { name: "Open report" }).getAttribute("href")).toBe(
      "/evaluations/executions/etr_9",
    );
  });
});

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionTriageResponse, ExecutionTriagesResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { DiagnoseTaskWithAi } from "../DiagnoseTaskWithAi";
import { ExecutionAiDiagnosisPanel } from "../ExecutionAiDiagnosis";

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
  useGetAgentConfig: () => ({ data: { data: { enabled: mocks.agentEnabled } } }),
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
  it("offers a read-only diagnosis of an ended execution", async () => {
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByRole("heading", { name: "AI Diagnosis" })).toBeTruthy();
    expect(screen.getByText("Read-only")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "AI Diagnosis" }));

    expect(mocks.mutate).toHaveBeenCalledWith(
      { executionId: "exec-1", data: undefined },
      expect.any(Object),
    );
    await expectNoA11yViolations();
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

  it("shows the newest diagnosis with its flagged qubits, summary, and chat", async () => {
    mocks.triages = { execution_id: "exec-1", latest: triage(), evaluations: [triage()] };
    wrap(<ExecutionAiDiagnosisPanel executionId="exec-1" executionStatus="failed" />);

    expect(screen.getByText("Completed")).toBeTruthy();
    expect(screen.getByText("12")).toBeTruthy();
    expect(screen.getByText("14")).toBeTruthy();
    expect(screen.getByText(/## Triage Summary/)).toBeTruthy();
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

  it("diagnoses one task result of the execution", async () => {
    wrap(
      <DiagnoseTaskWithAi
        executionId="exec-1"
        qid="12"
        taskId="spec-12"
        executionStatus="completed"
        flagged
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Diagnose with AI" }));

    expect(mocks.mutate).toHaveBeenCalledWith(
      { executionId: "exec-1", data: { qid: "12", task_id: "spec-12" } },
      expect.any(Object),
    );
    await expectNoA11yViolations();
  });

  it("shows the newest diagnosis of exactly this result", () => {
    const pending = triage({ qid: "12", task_id: "spec-12", status: "pending", summary: null });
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

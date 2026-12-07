import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionTriageResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { ExecutionDiagnosisDetailPageContent } from "../ExecutionDiagnosisDetailPageContent";

const mocks = vi.hoisted(() => ({
  triage: undefined as ExecutionTriageResponse | undefined,
  isError: false,
  isLoading: false,
  evaluationId: undefined as string | undefined,
  refetchInterval: undefined as
    | ((query: { state: { data?: { data: ExecutionTriageResponse } } }) => number | false)
    | undefined,
  agentEnabled: true,
  username: "owner",
  mutate: vi.fn(),
  push: vi.fn(),
  openMiniChatForSession: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: mocks.push }) }));

vi.mock("@/client/evaluation/evaluation", () => ({
  useGetExecutionDiagnosis: (
    evaluationId: string,
    options: { query: { refetchInterval: typeof mocks.refetchInterval } },
  ) => {
    mocks.evaluationId = evaluationId;
    mocks.refetchInterval = options.query.refetchInterval;
    return {
      data: mocks.triage ? { data: mocks.triage } : undefined,
      isLoading: mocks.isLoading,
      isError: mocks.isError,
    };
  },
}));
vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({
    data: {
      data: {
        enabled: mocks.agentEnabled,
        chat_models: [{ provider: "openai", name: "gpt-6-sol" }],
      },
    },
    isError: false,
  }),
}));
vi.mock("@/client/execution/execution", () => ({
  getGetExecutionTriageQueryKey: (executionId: string) => [`/executions/${executionId}/triage`],
  useGetExecutionTriage: () => ({ data: undefined }),
  useTriageExecution: () => ({ mutate: mocks.mutate, isPending: false }),
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: mocks.username }) }));
vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ openMiniChatForSession: mocks.openMiniChatForSession }),
}));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => ({ projectId: "lab-a" }) }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));
vi.mock("@/components/ui/CopyLinkButton", () => ({ CopyLinkButton: () => null }));
vi.mock("@/components/ui/MarkdownContent", () => ({
  MarkdownContent: ({ content }: { content: string }) => <div data-testid="report">{content}</div>,
}));
vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ path, qid }: { path: string[]; qid: string }) => (
    <span role="img" aria-label={`Figure of ${qid}`} data-src={path[0]} />
  ),
}));
vi.mock("next/link", () => ({
  default: ({
    children,
    href,
    className,
  }: {
    children: ReactNode;
    href: string;
    className?: string;
  }) => (
    <a href={href} className={className}>
      {children}
    </a>
  ),
}));

const REPORT =
  "## Triage Summary\n\n| Qubit | Classification |\n| --- | --- |\n| 12 | NEEDS_HUMAN |\n\n" +
  "## Detailed Findings\n\n### Qubit 12\n\nOnly a vertical bare resonator; no punch-out.";

function triage(override: Partial<ExecutionTriageResponse> = {}): ExecutionTriageResponse {
  return {
    evaluation_id: "etr_1",
    project_id: "lab-a",
    execution_id: "exec-1",
    execution_name: "bringupv3",
    chip_id: "144Qv2",
    qid: "12",
    task_id: null,
    mode: "triage_only",
    status: "completed",
    flagged_count: 1,
    flagged_qids: ["12"],
    flagged_task_ids: ["map-12"],
    summary: REPORT,
    evidence_tasks: [
      {
        task_id: "map-12",
        task_name: "CheckResonatorQubitMapping",
        qid: "12",
        status: "failed",
        figure_path: ["/fig/map-12.png"],
      },
    ],
    chat_session_id: "triage-exec-1-abc",
    triggered_by: "owner",
    model: "openai/gpt-6-sol",
    thinking: "high",
    evaluation_model: "google/gemini-4-pro",
    error: null,
    requested_at: "2026-12-07T09:00:00Z",
    started_at: "2026-12-07T09:00:00Z",
    completed_at: "2026-12-07T09:04:00Z",
    ...override,
  };
}

function renderPage() {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <ExecutionDiagnosisDetailPageContent evaluationId="etr_1" />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  mocks.triage = triage();
  mocks.isError = false;
  mocks.isLoading = false;
  mocks.agentEnabled = true;
  mocks.username = "owner";
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  mocks.mutate.mockReset();
});

describe("ExecutionDiagnosisDetailPageContent", () => {
  it("shows the diagnosis with its model, cited figures, and full report", async () => {
    renderPage();

    expect(mocks.evaluationId).toBe("etr_1");
    const breadcrumbs = screen.getByRole("navigation", { name: "Breadcrumb" });
    expect(
      within(breadcrumbs).getByRole("link", { name: "AI Evaluations" }).getAttribute("href"),
    ).toBe("/evaluations?scope=executions");
    expect(within(breadcrumbs).getByRole("link", { name: "bringupv3" }).getAttribute("href")).toBe(
      "/execution/144Qv2/exec-1?project=lab-a",
    );
    expect(screen.getByRole("heading", { name: "AI Diagnosis · bringupv3" })).toBeTruthy();
    expect(screen.getByText("Completed", { selector: ".badge" })).toBeTruthy();
    expect(screen.getByText("Qubit 12")).toBeTruthy();
    expect(screen.getByTestId("diagnosis-model").textContent).toBe(
      "gpt-6-sol · thinking high · eval gemini-4-pro",
    );
    expect(screen.getByText("openai/gpt-6-sol")).toBeTruthy();
    expect(screen.getByText("Evaluation model").nextElementSibling?.textContent).toBe(
      "google/gemini-4-pro",
    );
    expect(screen.getByRole("link", { name: "Open execution" }).getAttribute("href")).toBe(
      "/execution/144Qv2/exec-1?project=lab-a",
    );

    const cited = screen.getByRole("list", { name: "Cited tasks and figures" });
    expect(within(cited).getByText("CheckResonatorQubitMapping")).toBeTruthy();
    expect(within(cited).getByText("map-12")).toBeTruthy();
    expect(within(cited).getByRole("img", { name: "Figure of 12" })).toBeTruthy();
    expect(screen.getByTestId("report").textContent).toContain("## Detailed Findings");

    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    expect(mocks.openMiniChatForSession).toHaveBeenCalledWith("triage-exec-1-abc");
    await expectNoA11yViolations();
  });

  it("diagnoses the same scope again and opens the new diagnosis's report", () => {
    mocks.mutate.mockImplementation(
      (_variables: unknown, options: { onSuccess?: (response: unknown) => void }) =>
        options.onSuccess?.({ data: triage({ evaluation_id: "etr_2", status: "pending" }) }),
    );
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "Diagnose again" }));
    const dialog = screen.getByRole("dialog", { name: "Request AI diagnosis" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Start diagnosis" }));

    expect(mocks.mutate).toHaveBeenCalledWith(
      {
        executionId: "exec-1",
        data: { qid: "12", chat_model: { provider: "openai", name: "gpt-6-sol" } },
      },
      expect.any(Object),
    );
    expect(mocks.push).toHaveBeenCalledWith("/evaluations/executions/etr_2");
    expect(screen.queryByRole("dialog", { name: "Request AI diagnosis" })).toBeNull();
  });

  it("polls a diagnosis still running and offers no second one meanwhile", () => {
    mocks.triage = triage({ status: "running", summary: null, evidence_tasks: [] });
    renderPage();

    expect(screen.getByText("Diagnosing")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Diagnose again" })).toBeNull();
    expect(screen.getByText(/still diagnosing/)).toBeTruthy();
    expect(mocks.refetchInterval?.({ state: { data: { data: mocks.triage } } })).toBe(3_000);
    expect(mocks.refetchInterval?.({ state: { data: { data: triage() } } })).toBe(false);
  });

  it("names whose chat it is for another user's diagnosis", () => {
    mocks.username = "colleague";
    renderPage();

    expect(screen.getByText("Chat of owner")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Open chat" })).toBeNull();
  });

  it("says when the diagnosis cannot be loaded", async () => {
    mocks.triage = undefined;
    mocks.isError = true;
    renderPage();

    expect(screen.getByRole("alert").textContent).toContain("Failed to load this diagnosis");
    expect(screen.getByRole("link", { name: "AI Evaluations" })).toBeTruthy();
    await expectNoA11yViolations();
  });
});

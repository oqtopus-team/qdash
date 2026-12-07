import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionTriageResponse, ListExecutionTriagesResponse } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { ExecutionDiagnosesList } from "../ExecutionDiagnosesList";

const mocks = vi.hoisted(() => ({
  response: undefined as ListExecutionTriagesResponse | undefined,
  isError: false,
  params: undefined as Record<string, unknown> | undefined,
  openMiniChatForSession: vi.fn(),
}));

vi.mock("@/client/evaluation/evaluation", () => ({
  useListExecutionTriages: (params: Record<string, unknown>) => {
    mocks.params = params;
    return {
      data: mocks.response ? { data: mocks.response } : undefined,
      isLoading: false,
      isError: mocks.isError,
      isFetching: false,
      refetch: vi.fn(),
    };
  },
}));
vi.mock("@/contexts/ProjectContext", () => ({ useProject: () => ({ projectId: "lab-a" }) }));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: "owner" }) }));
vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ openMiniChatForSession: mocks.openMiniChatForSession }),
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

function triage(override: Partial<ExecutionTriageResponse> = {}): ExecutionTriageResponse {
  return {
    evaluation_id: "etr_1",
    project_id: "lab-a",
    execution_id: "exec-1",
    execution_name: "bringup",
    chip_id: "64Q",
    status: "completed",
    flagged_count: 1,
    flagged_qids: ["12"],
    summary: "## Triage Summary\n\n| Qubit | Classification |\n| --- | --- |\n| 12 | DEAD |",
    chat_session_id: "triage-exec-1-abc",
    triggered_by: "owner",
    requested_at: "2026-12-07T09:00:00Z",
    ...override,
  };
}

function list(items: ExecutionTriageResponse[], total = items.length, skip = 0) {
  return { evaluations: items, skip, limit: 25, has_more: skip + items.length < total, total };
}

const setPage = vi.fn();
const onClearChip = vi.fn();

function renderList(chipId = "", page = 1) {
  return render(
    <ExecutionDiagnosesList
      chipId={chipId}
      page={page}
      setPage={setPage}
      onClearChip={onClearChip}
    />,
  );
}

beforeEach(() => {
  mocks.response = list([]);
  mocks.isError = false;
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ExecutionDiagnosesList", () => {
  it("lists each diagnosis with its execution, status, flagged qubits, and summary", async () => {
    mocks.response = list([
      triage({
        model: "anthropic/claude-opus-5-5",
        thinking: "high",
        evaluation_model: "bedrock/anthropic.claude-sonnet-5-5",
        include_provenance: false,
        duration_ms: 24_300,
        usage: { input_tokens: 15_000, output_tokens: 3_400, total_tokens: 18_400, cost_usd: 0.12 },
      }),
      triage({
        evaluation_id: "etr_2",
        model: "openai/gpt-6",
        execution_id: "exec-2",
        execution_name: "",
        status: "running",
        qid: "14",
        summary: null,
        include_provenance: true,
        chat_session_id: "triage-exec-2",
        triggered_by: "colleague",
      }),
    ]);
    renderList("64Q");

    expect(mocks.params).toEqual({ chip_id: "64Q", skip: 0, limit: 25 });
    const [first, second] = screen.getAllByRole("listitem");
    expect(within(first).getByRole("link", { name: "bringup" }).getAttribute("href")).toBe(
      "/execution/64Q/exec-1?project=lab-a",
    );
    expect(within(first).getByText("Completed")).toBeTruthy();
    expect(within(first).getByText("Whole execution")).toBeTruthy();
    expect(within(first).getByText("12 · DEAD")).toBeTruthy();
    expect(within(first).getByRole("link", { name: "Open report" }).getAttribute("href")).toBe(
      "/evaluations/executions/etr_1",
    );
    expect(within(first).getByTestId("diagnosis-model").textContent).toBe(
      "claude-opus-5-5 · thinking high · eval anthropic.claude-sonnet-5-5 · Provenance: Off · 24.3s · 18.4k tokens",
    );
    expect(within(first).getByTestId("diagnosis-meta-usage").getAttribute("title")).toContain(
      "Cost: $0.12",
    );
    fireEvent.click(within(first).getByRole("button", { name: "Open chat" }));
    expect(mocks.openMiniChatForSession).toHaveBeenCalledWith("triage-exec-1-abc");

    expect(within(second).getByRole("link", { name: "exec-2" })).toBeTruthy();
    expect(within(second).getByText("Diagnosing")).toBeTruthy();
    expect(within(second).getByText("Qubit 14")).toBeTruthy();
    expect(within(second).getByRole("link", { name: "Open report" }).getAttribute("href")).toBe(
      "/evaluations/executions/etr_2",
    );
    expect(within(second).getByTestId("diagnosis-model").textContent).toBe(
      "gpt-6 · Provenance: On",
    );
    expect(within(second).getByText("Chat of colleague")).toBeTruthy();
    expect(screen.getByText("Diagnoses 1-2 of 2")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("pages through older diagnoses", () => {
    mocks.response = list([triage()], 30, 25);
    renderList("", 2);

    expect(mocks.params).toEqual({ chip_id: undefined, skip: 25, limit: 25 });
    expect(screen.getByText("Page 2 of 2")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Previous" }));
    expect(setPage).toHaveBeenCalledWith(1);
  });

  it("offers to clear the chip filter when the chip has no diagnoses", () => {
    renderList("64Q");

    fireEvent.click(screen.getByRole("button", { name: "Clear chip filter" }));
    expect(onClearChip).toHaveBeenCalled();
  });

  it("says where diagnoses come from when there are none", () => {
    renderList();

    expect(screen.getByText("No execution diagnoses")).toBeTruthy();
  });
});

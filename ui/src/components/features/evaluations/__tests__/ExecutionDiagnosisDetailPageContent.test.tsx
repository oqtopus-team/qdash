import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ExecutionDiagnosisBundleResponse, ExecutionTriageResponse } from "@/schemas";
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
  bundle: undefined as ExecutionDiagnosisBundleResponse | undefined,
  bundleReads: [] as string[],
  bundleKeys: [] as (readonly unknown[])[],
  bundleFor: undefined as ((version: string) => ExecutionDiagnosisBundleResponse) | undefined,
  getBundle: vi.fn(),
  saveBlob: vi.fn(),
  copyText: vi.fn(),
  toastError: vi.fn(),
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
  getGetExecutionDiagnosisBundleQueryKey: (evaluationId: string) => [
    `/evaluations/executions/${evaluationId}/bundle`,
  ],
  useGetExecutionDiagnosisBundle: (
    evaluationId: string,
    options: { query: { queryKey: readonly unknown[] } },
  ) => {
    mocks.bundleReads.push(evaluationId);
    mocks.bundleKeys.push(options.query.queryKey);
    // A real query reads again under a new key; the mock answers for the key's version.
    const version = String(options.query.queryKey[options.query.queryKey.length - 1]);
    const answer = mocks.bundleFor ? mocks.bundleFor(version) : mocks.bundle;
    return {
      data: answer ? { data: answer } : undefined,
      isLoading: false,
      isError: false,
    };
  },
  getExecutionDiagnosisBundle: mocks.getBundle,
}));
vi.mock("@/lib/utils/download", () => ({ saveBlob: mocks.saveBlob }));
vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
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
  useToast: () => ({ success: vi.fn(), error: mocks.toastError }),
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
    ...rest
  }: {
    children: ReactNode;
    href: string;
    className?: string;
    "aria-label"?: string;
    title?: string;
  }) => (
    <a href={href} className={className} aria-label={rest["aria-label"]} title={rest.title}>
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
    include_provenance: false,
    duration_ms: 72_400,
    usage: {
      input_tokens: 12_000,
      output_tokens: 2_400,
      cache_read_tokens: 4_000,
      total_tokens: 18_400,
      cost_usd: 0.0815,
    },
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

const TRIAGE_CONTEXT = {
  execution: { execution_id: "exec-1", chip_id: "144Qv2" },
  flagged_qids: ["12"],
  qids_omitted: [],
  qubits: [
    {
      qid: "12",
      flagged: [{ flag: "failed", name: "CheckResonatorQubitMapping" }],
      provenance: {
        status: "ok",
        chip_id: "144Qv2",
        parameter_history: [
          {
            status: "ok",
            parameter_name: "resonator_frequency",
            total_versions: 2,
            versions: [
              { value: 10.3, unit: "GHz" },
              { value: 10.25, unit: "GHz" },
            ],
            latest_value: 10.3,
            previous_value: 10.25,
            delta_from_previous: 0.050000000000000711,
          },
          { status: "failed", parameter_name: "optimal_power", error: "HTTP 500" },
        ],
        missing_parameters: ["t1", "qubit_frequency"],
        lineage: [{ status: "ok" }],
        input_lineage: [
          {
            status: "ok",
            task_id: "map-12",
            task_name: "CheckResonatorQubitMapping",
            task_status: "failed",
            inputs: [
              {
                depth: 1,
                parameter_name: "resonator_frequency",
                qid: "12",
                value: 10.3,
                unit: "GHz",
                version: 2,
                task_name: "CheckResonatorSpectroscopy",
                task_id: "crs-12",
                execution_id: "exec-1",
                same_execution: true,
                producer_status: "completed",
              },
              {
                depth: 3,
                parameter_name: "readout_amplitude",
                value: 0.04,
                version: 1,
                task_name: "CheckReadoutAmplitude",
                task_id: "amp-12",
                execution_id: "exec-0",
                same_execution: false,
                producer_status: "completed",
              },
            ],
            dropped_other_chip: 1,
          },
        ],
      },
      figure_handles: [{ task_id: "map-12" }, { task_id: "crs-12" }],
    },
  ],
  cooldown: {
    status: "ok",
    cooldown_id: "cd-1",
    cryo_id: "mackerel",
    wiring: { status: "ok", entries: [{ anomaly: true }, { anomaly: false }] },
  },
};

function bundle(override: Partial<ExecutionDiagnosisBundleResponse> = {}) {
  return {
    ...triage({ tool_call_count: 2, has_evidence_bundle: true }),
    bundle_version: 1 as const,
    triage_context: TRIAGE_CONTEXT,
    tool_trace: [
      {
        tool: "qdash_build_execution_triage_context",
        label: "Build execution triage context",
        is_error: false,
        duration_ms: 1_200,
        figures: [],
      },
      {
        tool: "qcal_evaluate",
        is_error: true,
        duration_ms: 9_400,
        figures: [],
        evaluation: {
          model: "google/gemini-4-pro",
          task_id: "map-12",
          status: "NO_SIGNAL",
          outcome: "anomalous",
        },
      },
    ],
    ...override,
  };
}

beforeEach(() => {
  mocks.triage = triage();
  mocks.bundle = bundle();
  mocks.bundleReads = [];
  mocks.bundleKeys = [];
  mocks.bundleFor = undefined;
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
      "gpt-6-sol · thinking high · eval gemini-4-pro · Provenance: Off · 1m 12s · 18.4k tokens",
    );
    const stat = (label: string) => screen.getByText(label, { selector: "dt" }).nextElementSibling;
    expect(stat("Provenance")?.textContent).toBe("Off");
    expect(stat("Duration")?.textContent).toBe("1m 12s");
    expect(stat("Tokens")?.textContent).toBe("18.4k tokens");
    expect(stat("Tokens")?.querySelector("[title]")?.getAttribute("title")).toBe(
      "Input: 16,000 (12,000 uncached, 4,000 cache read)\nOutput: 2,400\nTotal: 18,400\nCost: $0.08",
    );
    expect(stat("Cost")?.textContent).toBe("$0.08");
    expect(screen.getByText("openai/gpt-6-sol")).toBeTruthy();
    expect(screen.getByText("Evaluation model").nextElementSibling?.textContent).toBe(
      "google/gemini-4-pro",
    );
    expect(screen.getByRole("link", { name: "Open execution" }).getAttribute("href")).toBe(
      "/execution/144Qv2/exec-1?project=lab-a",
    );

    const cited = screen.getByRole("list", { name: "Cited tasks and figures" });
    expect(within(cited).getByText("CheckResonatorQubitMapping")).toBeTruthy();
    expect(within(cited).getByRole("link", { name: "map-12" }).getAttribute("href")).toBe(
      "/task-results/map-12",
    );
    expect(
      within(cited)
        .getByRole("link", { name: "task.md of CheckResonatorQubitMapping" })
        .getAttribute("href"),
    ).toBe("/knowledge/CheckResonatorQubitMapping");
    expect(within(cited).getByRole("img", { name: "Figure of 12" })).toBeTruthy();
    expect(screen.getByTestId("report").textContent).toContain("## Detailed Findings");

    fireEvent.click(screen.getByRole("button", { name: "Open chat" }));
    expect(mocks.openMiniChatForSession).toHaveBeenCalledWith("triage-exec-1-abc");
    await expectNoA11yViolations();
  });

  it("links the scope, the execution, and each flagged qubit", () => {
    renderPage();

    expect(screen.getByRole("link", { name: "Qubit 12" }).getAttribute("href")).toBe(
      "/chip/144Qv2/qubit/12",
    );
    expect(screen.getByRole("link", { name: "exec-1" }).getAttribute("href")).toBe(
      "/execution/144Qv2/exec-1?project=lab-a",
    );
    const flagged = screen.getByText("Flagged", { selector: "dt" }).nextElementSibling;
    expect(
      within(flagged as HTMLElement)
        .getByRole("link")
        .getAttribute("href"),
    ).toBe("/chip/144Qv2/qubit/12");
    cleanup();

    mocks.triage = triage({ task_id: "map-12", flagged_qids: ["12-13"] });
    renderPage();
    expect(screen.getByRole("link", { name: "Task map-12" }).getAttribute("href")).toBe(
      "/task-results/map-12",
    );
    // A coupling has no qubit page.
    const coupling = screen.getByText("Flagged", { selector: "dt" }).nextElementSibling;
    expect(within(coupling as HTMLElement).queryByRole("link")).toBeNull();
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
        data: {
          include_provenance: true,
          qid: "12",
          chat_model: { provider: "openai", name: "gpt-6-sol" },
        },
      },
      expect.any(Object),
    );
    expect(mocks.push).toHaveBeenCalledWith("/evaluations/executions/etr_2");
    expect(screen.queryByRole("dialog", { name: "Request AI diagnosis" })).toBeNull();
  });

  it("polls a diagnosis still running and offers no second one meanwhile", () => {
    mocks.triage = triage({
      status: "running",
      summary: null,
      evidence_tasks: [],
      duration_ms: null,
      usage: null,
    });
    renderPage();

    expect(screen.getByText("Diagnosing")).toBeTruthy();
    for (const label of ["Duration", "Tokens", "Cost"]) {
      expect(screen.getByText(label, { selector: "dt" }).nextElementSibling?.textContent).toBe("-");
    }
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

  it("downloads the diagnosis bundle as one JSON file", async () => {
    mocks.getBundle.mockResolvedValue({ data: mocks.bundle });
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));

    await waitFor(() => expect(mocks.saveBlob).toHaveBeenCalledTimes(1));
    expect(mocks.getBundle).toHaveBeenCalledWith("etr_1");
    const [blob, filename] = mocks.saveBlob.mock.calls[0] as [Blob, string];
    expect(filename).toBe("diagnosis-exec-1-etr_1.json");
    expect(blob.type).toBe("application/json");
    const saved = JSON.parse(await blob.text());
    expect(saved.triage_context.flagged_qids).toEqual(["12"]);
    expect(saved.tool_trace).toHaveLength(2);
    expect(saved.model).toBe("openai/gpt-6-sol");
  });

  it("reports a bundle that cannot be downloaded", async () => {
    mocks.getBundle.mockRejectedValue({ response: { data: { detail: "not found" } } });
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "Download JSON" }));

    await waitFor(() => expect(mocks.toastError).toHaveBeenCalledWith("not found"));
    expect(mocks.saveBlob).not.toHaveBeenCalled();
  });

  it("reads the tool trace and triage context only once the section is opened", async () => {
    mocks.triage = triage({ tool_call_count: 2, has_evidence_bundle: true });
    const { container } = renderPage();

    const toggle = screen.getByText("Provenance & tool trace");
    expect(toggle.textContent).toContain("2 tool calls");
    expect(mocks.bundleReads).toEqual([]);

    const details = container.querySelector("details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));

    const trace = await screen.findByRole("list", { name: "Tool trace" });
    expect(mocks.bundleReads).toContain("etr_1");
    const steps = within(trace).getAllByRole("listitem");
    expect(steps[0].textContent).toContain("qdash_build_execution_triage_context");
    expect(steps[0].textContent).toContain("1.2s");
    expect(within(steps[1]).getByText("Error")).toBeTruthy();
    expect(steps[1].textContent).toContain(
      "status NO_SIGNAL · outcome anomalous · google/gemini-4-pro · map-12",
    );

    const context = screen.getByRole("list", { name: "Triage context by qubit" });
    const [q12] = within(context).getAllByRole("listitem");
    expect(q12.textContent).toContain("failed CheckResonatorQubitMapping");
    expect(q12.textContent).toContain("Provenance: ok · 1 lineage trace(s) · 2 figure handle(s)");
    expect(q12.textContent).toContain(
      "resonator_frequency: 10.3 GHz (previous 10.25 GHz, +0.05 GHz) · 2 version(s)",
    );
    expect(q12.textContent).toContain("optimal_power: read failed HTTP 500");
    expect(q12.textContent).toContain("No history on this chip: t1, qubit_frequency");
    const lineage = within(q12).getByRole("list", { name: "Input lineage" });
    expect(lineage.textContent).toContain("Inputs of CheckResonatorQubitMapping (map-12) · failed");
    expect(lineage.textContent).toContain("1 node(s) from another chip dropped");
    expect(
      within(lineage)
        .getByRole("link", { name: "CheckResonatorSpectroscopy (crs-12)" })
        .getAttribute("href"),
    ).toBe("/task-results/crs-12");
    expect(
      within(lineage)
        .getByRole("link", { name: "CheckReadoutAmplitude (amp-12)" })
        .getAttribute("href"),
    ).toBe("/task-results/amp-12");
    expect(within(lineage).getByRole("link", { name: "exec-0" }).getAttribute("href")).toBe(
      "/execution/144Qv2/exec-0",
    );
    expect(lineage.textContent).toContain("this execution");
    expect(
      screen.getByText(/Cooldown: ok · cd-1 \(mackerel\); 1 anomalous of 2 wiring line/),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Copy JSON" }));
    await waitFor(() => expect(mocks.copyText).toHaveBeenCalledTimes(1));
    expect(JSON.parse(mocks.copyText.mock.calls[0][0] as string)).toEqual(TRIAGE_CONTEXT);
    await expectNoA11yViolations();
  });

  it("reads an open section's bundle again once a running diagnosis completes", async () => {
    const running = triage({
      status: "running",
      summary: null,
      completed_at: null,
      tool_call_count: null,
    });
    const completed = triage({ tool_call_count: 2, has_evidence_bundle: true });
    // While the Agent runs the stored bundle is empty; once it settles it holds the evidence.
    mocks.bundleFor = (version) =>
      version.startsWith("running")
        ? bundle({ ...running, triage_context: null, tool_trace: [] })
        : bundle();
    mocks.triage = running;
    const { container, rerender } = renderPage();

    const details = container.querySelector("details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));
    expect(await screen.findByText("No tool calls were recorded.")).toBeTruthy();

    mocks.triage = completed;
    rerender(
      <QueryClientProvider client={new QueryClient()}>
        <ExecutionDiagnosisDetailPageContent evaluationId="etr_1" />
      </QueryClientProvider>,
    );

    const trace = await screen.findByRole("list", { name: "Tool trace" });
    expect(within(trace).getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByText(/No triage context was recorded/)).toBeNull();
    const versions = mocks.bundleKeys.map((key) => String(key[key.length - 1]));
    expect(versions[0]).toBe("running::");
    expect(versions[versions.length - 1]).toBe("completed:2026-12-07T09:04:00Z:2");
    expect(mocks.bundleKeys[mocks.bundleKeys.length - 1]?.[0]).toBe(
      "/evaluations/executions/etr_1/bundle",
    );
  });

  it("says when a diagnosis recorded no trace or context", async () => {
    mocks.bundle = bundle({ triage_context: null, tool_trace: [] });
    const { container } = renderPage();

    const details = container.querySelector("details") as HTMLDetailsElement;
    details.open = true;
    fireEvent(details, new Event("toggle"));

    expect(await screen.findByText("No tool calls were recorded.")).toBeTruthy();
    expect(screen.getByText(/No triage context was recorded/)).toBeTruthy();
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

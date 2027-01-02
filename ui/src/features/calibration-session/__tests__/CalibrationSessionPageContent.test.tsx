import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { CalibrationSessionPageContent } from "@/features/calibration-session/CalibrationSessionPageContent";
import { formatDateTime } from "@/lib/utils/datetime";
import { expectNoA11yViolations } from "@/test/a11y";
import {
  SESSION_RETURN_SEARCH_DEFAULTS,
  sessionReturnSearchSchema,
} from "@/hooks/url-state/useSessionReturnUrlState";
import { renderAtRoute } from "@/test/router";
import { workflowOverviewFixture } from "@/features/execution/__tests__/workflowOverviewFixture";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

const state = vi.hoisted(() => ({
  detail: null as null | Record<string, unknown>,
  username: "alice",
  requests: [] as Array<{ key: unknown[]; project: unknown }>,
  refetchInterval: null as null | ((query: unknown) => number | false),
  agentEnabled: false,
  triage: vi.fn(),
  openChat: vi.fn(),
  /** What the run endpoint answers, by run ID; a run without an entry is still loading. */
  runDetails: {} as Record<string, Record<string, unknown>>,
  runRequests: [] as { runId: string; enabled: unknown; key: unknown; project: unknown }[],
}));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({ data: { data: { enabled: state.agentEnabled } } }),
}));
vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);
vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => ({ openMiniChatForSession: state.openChat }),
}));
vi.mock("@/components/ui/MarkdownContent", () => ({
  MarkdownContent: ({ content }: { content: string }) => (
    <div data-testid="markdown">{content}</div>
  ),
}));

vi.mock("@/features/agent-session/useLinkedProject", () => ({
  useLinkedProject: () => ({ status: "ready", projectId: "lab-a" }),
  projectRequest: (projectId: string) => ({ headers: { "X-Project-Id": projectId } }),
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ username: state.username }) }));
// The audit timeline reads its own pages; it is tested on its own.
vi.mock("@/features/calibration-session/CalibrationSessionAuditTimeline", () => ({
  CalibrationSessionAuditTimeline: ({ projectId }: { projectId: string }) => (
    <div data-testid="calibration-audit" data-project={projectId} />
  ),
}));
vi.mock("@/client/calibration-session/calibration-session", () => ({
  getGetCalibrationSessionQueryKey: (id: string) => [`/calibration-sessions/${id}`],
  getGetCalibrationSessionRunQueryKey: (id: string, runId: string) => [
    `/calibration-sessions/${id}/runs/${runId}`,
  ],
  useGetCalibrationSessionRun: (
    _id: string,
    runId: string,
    _params: unknown,
    options: {
      query: { queryKey: unknown[]; enabled: boolean };
      request?: { headers: Record<string, string> };
    },
  ) => {
    const { enabled, queryKey } = options.query;
    if (!enabled) return { data: undefined, isLoading: false, isError: false };
    state.runRequests.push({
      runId,
      enabled,
      key: queryKey,
      project: options.request?.headers["X-Project-Id"],
    });
    const detail = state.runDetails[runId];
    return { data: detail && { data: detail }, isLoading: !detail, isError: false };
  },
  useGetCalibrationSession: (
    _id: string,
    options: {
      query: { queryKey: unknown[]; refetchInterval?: (query: unknown) => number | false };
      request?: { headers: Record<string, string> };
    },
  ) => {
    state.refetchInterval = options.query.refetchInterval ?? null;
    state.requests.push({
      key: options.query.queryKey,
      project: options.request?.headers["X-Project-Id"],
    });
    return {
      data: state.detail ? { data: state.detail } : undefined,
      isLoading: false,
      isError: false,
      refetch: vi.fn(),
    };
  },
  useCloseCalibrationSession: () => ({ mutate: vi.fn(), isPending: false }),
  useTriageCalibrationSessionRun: () => ({ mutate: state.triage, isPending: false }),
}));

const DETAIL = {
  calibration_session_id: "cs-1",
  project_id: "lab-a",
  chip_id: "64Qv3",
  objective: "Bring up qubits 0 and 1",
  created_by: "alice",
  status: "open",
  created_at: "2026-11-23T00:00:00Z",
  updated_at: "2026-11-23T00:00:00Z",
  runs: [
    {
      run_id: "cpr-1",
      calibration_session_id: "cs-1",
      chip_id: "64Qv3",
      idempotency_key: "k",
      requested_by: "alice",
      dispatch_status: "dispatched",
      attempts: 1,
      run_name: "coarse-then-coherence",
      backend_name: "qubex",
      flow_run_id: "fr-1",
      execution_id: "exec-1",
      error: "",
      requested_at: "2026-11-23T00:00:00Z",
      updated_at: "2026-11-23T00:00:00Z",
      run_progress: {
        name: "coarse-then-coherence",
        flow_run_id: "fr-1",
        root_execution_id: "exec-1",
        status: "running",
        steps: [
          { index: 1, name: "one_qubit_check", status: "completed", execution_id: "exec-1" },
          { index: 2, name: "filter_by_status", status: "skipped", kind: "filter" },
          { index: 3, name: "coherence", status: "running", execution_id: "exec-3" },
        ],
      },
      executions: [],
    },
    {
      run_id: "cpr-2",
      calibration_session_id: "cs-1",
      chip_id: "64Qv3",
      idempotency_key: "k2",
      requested_by: "alice",
      dispatch_status: "unknown",
      attempts: 1,
      run_name: "fine",
      backend_name: "",
      error: "RuntimeError",
      requested_at: "2026-11-23T00:00:00Z",
      updated_at: "2026-11-23T00:00:00Z",
      executions: [],
    },
  ],
  agent_sessions: [
    {
      session_id: "as-1",
      status: "waiting_for_human",
      created_by: "alice",
      created_at: "2026-11-23T00:00:00Z",
      expires_at: "2026-11-23T06:00:00Z",
      autonomy: "auto",
      qids: ["0"],
      allowed_tasks: ["CheckRabi"],
      action_count: 2,
      executions: [{ execution_id: "exec-9", status: "completed" }],
    },
  ],
  close_blockers: ["run cpr-1 is running", "agent session as-1 waits for a person"],
  unknown_runs: ["cpr-2"],
};

function renderPage(searchParams = "") {
  return renderAtRoute(<CalibrationSessionPageContent calibrationSessionId="cs-1" />, {
    url: searchParams ? `/calibration-sessions/cs-1?${searchParams}` : "/calibration-sessions/cs-1",
    path: "/calibration-sessions/$calibrationSessionId",
    validateSearch: sessionReturnSearchSchema,
    searchDefaults: SESSION_RETURN_SEARCH_DEFAULTS,
  });
}

afterEach(cleanup);
beforeEach(() => {
  state.detail = DETAIL;
  state.username = "alice";
  state.requests = [];
  state.runDetails = {};
  state.runRequests = [];
  state.agentEnabled = false;
  state.triage.mockReset();
  state.openChat.mockReset();
});

describe("CalibrationSessionPageContent", () => {
  it("names an automatic session and what each of its runs launched", async () => {
    const [first] = DETAIL.runs;
    state.detail = {
      ...DETAIL,
      origin: "automatic",
      objective: "Workflow nightly_1q",
      runs: [{ ...first, run_kind: "workflow", run_name: "nightly_1q", trigger: "schedule" }],
    };
    await renderPage();
    expect(screen.getByText("Automatic")).toBeTruthy();
    expect(screen.getByText(/QDash created it for a run started without a session/)).toBeTruthy();
    const [run] = screen.getAllByTestId("calibration-run");
    expect(within(run).getByText("nightly_1q")).toBeTruthy();
    expect(within(run).getByText("Workflow")).toBeTruthy();
    expect(within(run).getByText("Scheduled")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Copy link" })).toBeTruthy();
  });

  it("shows one calibration run with every step execution, and the agent session with its executions", async () => {
    await renderPage();
    expect(state.requests[0]).toEqual({
      key: ["/calibration-sessions/cs-1", "lab-a"],
      project: "lab-a",
    });
    expect(screen.getByText("Bring up qubits 0 and 1")).toBeTruthy();

    const [run, unknown] = screen.getAllByTestId("calibration-run");
    expect(within(run).getByRole("link", { name: "exec-1" }).getAttribute("href")).toBe(
      "/execution/64Qv3/exec-1?project=lab-a",
    );
    expect(within(run).getByRole("link", { name: "exec-3" }).getAttribute("href")).toBe(
      "/execution/64Qv3/exec-3?project=lab-a",
    );
    expect(within(run).getByText("2. filter_by_status")).toBeTruthy();
    expect(within(unknown).getByText("Start unknown")).toBeTruthy();
    expect(within(unknown).getByText(/may be running/)).toBeTruthy();

    const agent = screen.getByTestId("calibration-agent-session");
    expect(within(agent).getByRole("link", { name: "Agent session" }).getAttribute("href")).toBe(
      "/agent-sessions/as-1?project=lab-a",
    );
    expect(within(agent).getByText(/Autonomous calibration/)).toBeTruthy();
    expect(within(agent).getByRole("link", { name: "exec-9" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "Close session" })).toBeTruthy();
  });

  it("labels only a reported agent tool run, and says it is reported", async () => {
    const [manual, tool] = [
      (DETAIL.runs as Array<Record<string, unknown>>)[0],
      {
        ...(DETAIL.runs as Array<Record<string, unknown>>)[0],
        run_id: "cpr-3",
        reported_origin: {
          source: "agent_tool",
          tool: "qdash_run_calibration",
          client: "pi-qdash",
        },
      },
    ];
    state.detail = { ...DETAIL, runs: [manual, tool] };
    await renderPage();
    const [manualRow, toolRow] = screen.getAllByTestId("calibration-run");
    expect(within(manualRow).queryByTestId("reported-origin-badge")).toBeNull();
    const badge = within(toolRow).getByTestId("reported-origin-badge");
    expect(badge.textContent).toBe("Agent tool, reported");
    expect(badge.getAttribute("title")).toContain("QDash does not verify");
    expect(within(toolRow).queryByText("Agent")).toBeNull();
  });

  it("offers closing only to its creator while it is open, and says that it grants nothing", async () => {
    state.username = "bob";
    const { unmount } = await renderPage();
    expect(screen.queryByRole("button", { name: "Close session" })).toBeNull();
    expect(screen.getByText(/It grants nothing/)).toBeTruthy();
    unmount();

    state.username = "alice";
    state.detail = { ...DETAIL, status: "closed", closed_by: "alice", closing_note: "done" };
    await renderPage();
    expect(screen.queryByRole("button", { name: "Close session" })).toBeNull();
    expect(screen.getByText("Closed", { selector: ".badge" })).toBeTruthy();
  });

  it("labels an automatic close as QDash's, not a person's", async () => {
    state.detail = {
      ...DETAIL,
      origin: "automatic",
      status: "closed",
      closed_by: "system:auto-close",
      close_origin: "automatic",
      closing_note: "Closed automatically: everything started in this session ended.",
    };
    await renderPage();
    expect(screen.getByText(/Automatically, when its work ended/)).toBeTruthy();
    expect(screen.queryByText(/system:auto-close/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Close session" })).toBeNull();
  });

  it("says when the lists are cut, and counts every child", async () => {
    state.detail = { ...DETAIL, run_total: 140, agent_session_total: 1 };
    await renderPage();
    const [cut] = screen.getAllByTestId("calibration-list-cut");
    expect(cut.textContent).toBe(
      "Showing the latest 2 of 140 runs. Close checks every one of them.",
    );
    expect(screen.getAllByTestId("calibration-list-cut")).toHaveLength(1);
    expect(screen.getByText("140")).toBeTruthy();
  });

  it("asks to acknowledge agent session starts whose outcome is unknown", async () => {
    state.detail = {
      ...DETAIL,
      close_blockers: [],
      unknown_runs: [],
      unknown_starts: [
        {
          reservation_id: "csr-1",
          kind: "agent_session",
          child_id: "as-lost",
          reserved_by: "alice",
          reserved_at: "2026-11-23T00:00:00Z",
        },
      ],
    };
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Close session" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/agent sessions as-lost were being started/)).toBeTruthy();
    expect(within(dialog).getByText(/never admitted/)).toBeTruthy();
    const confirm = within(dialog).getByRole("button", { name: "Close session" });
    expect(confirm.hasAttribute("disabled")).toBe(true);
    fireEvent.click(within(dialog).getByRole("checkbox"));
    expect(confirm.hasAttribute("disabled")).toBe(false);
  });

  it("says an admitted calibration run with an unknown start may still start after closing", async () => {
    state.detail = { ...DETAIL, close_blockers: [], unknown_runs: ["cpr-2"] };
    await renderPage();
    fireEvent.click(screen.getByRole("button", { name: "Close session" }));
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/may still start after I close/)).toBeTruthy();
    expect(within(dialog).getByText(/cancels nothing already admitted/)).toBeTruthy();
  });

  it("marks an agent session that is not admitted", async () => {
    const [agent] = DETAIL.agent_sessions;
    state.detail = {
      ...DETAIL,
      agent_sessions: [{ ...agent, calibration_admission: "pending" }],
    };
    await renderPage();
    const row = screen.getByTestId("calibration-agent-session");
    expect(within(row).getByText("Not admitted yet")).toBeTruthy();
  });

  it("names empty sections", async () => {
    state.detail = { ...DETAIL, runs: [], agent_sessions: [], close_blockers: [] };
    await renderPage();
    expect(screen.getByText("No runs")).toBeTruthy();
    expect(screen.getByText("No agent sessions")).toBeTruthy();
  });

  it("shows the search progression from recorded decisions and the audit for the same project", async () => {
    const measured = (fields: Record<string, unknown>) => ({
      evidence_status: "complete",
      execution_ids: ["exec-9"],
      tasks: [],
      ...fields,
    });
    state.detail = {
      ...DETAIL,
      tracked_parameters: ["zx90_gate_time", "zx90_gate_fidelity", "cr_amplitude"],
      decision_total: 4,
      experiments: [
        {
          sequence: 1,
          decision_id: "cd-1",
          stage: "baseline",
          candidate_id: "incumbent",
          target: "0-1",
          requested_changes: [],
          rationale: "Latest validated chain",
          recorded_at: "2026-11-23T00:00:00Z",
          calibration_run_id: null,
          parameter_checks: [],
          measured: measured({
            measurements: {
              zx90_gate_time: {
                value: 256,
                unit: "ns",
                task_id: "t1",
                task_name: "CreateZX90",
                execution_id: "e",
              },
              zx90_gate_fidelity: {
                value: 0.99,
                error: 0.002,
                unit: "",
                task_id: "t2",
                task_name: "IRB",
                execution_id: "e",
              },
            },
          }),
        },
        {
          sequence: 2,
          decision_id: "cd-2",
          stage: "screening",
          candidate_id: "c03",
          target: "0-1",
          requested_changes: [
            {
              task_name: "CheckCrossResonance",
              parameter: "adiabatic_safe_factor",
              value: 0.8,
              previous: 0.75,
            },
          ],
          rationale: "The factor binds",
          recorded_at: "2026-11-23T00:10:00Z",
          calibration_run_id: "cpr-9",
          parameter_checks: [
            {
              task_name: "CheckCrossResonance",
              parameter: "adiabatic_safe_factor",
              requested: 0.8,
              in_spec: 0.8,
              executed: 0.75,
              consistent: false,
              missing: [],
            },
          ],
          measured: measured({
            measurements: {
              zx90_gate_time: {
                value: 208,
                unit: "ns",
                task_id: "t3",
                task_name: "CreateZX90",
                execution_id: "e",
              },
              x90_gate_fidelity: {
                value: 0.998,
                error: 0,
                unit: "",
                task_id: "t4",
                task_name: "X90InterleavedRandomizedBenchmarking",
                execution_id: "e",
              },
            },
            execution_seconds: 600,
          }),
        },
        {
          sequence: 3,
          decision_id: "cd-3",
          stage: "screening",
          candidate_id: "c04",
          target: "0-1",
          requested_changes: [],
          rationale: "Declined by the user",
          recorded_at: "2026-11-23T00:20:00Z",
          calibration_run_id: null,
          parameter_checks: [],
          measured: { evidence_status: "not_run" },
        },
      ],
      recommendation: {
        decision_id: "cd-4",
        calibration_session_id: "cs-1",
        final: true,
        conclusion: { outcome: "keep_baseline", recommended_candidate_id: "incumbent" },
        interpretation: "c03 was not confirmed.",
        next_action: "complete",
        recorded_by: "alice",
        recorded_at: "2026-11-23T00:30:00Z",
        model: { provider: "local", model_id: "qwen", host: "pi" },
      },
      latest_requested_run: {
        calibration_run_id: "cpr-9",
        requested_at: "2026-11-23T00:10:00Z",
        dispatch_status: "dispatched",
        execution_outcome: "completed",
        decision_id: "cd-3",
        candidate_id: "c03",
        execution_ids: ["exec-9"],
        candidate_is_recommended: false,
        missing: ["an authoritative record of what this run wrote to the hardware"],
      },
    };
    await renderPage();
    const progress = screen.getByRole("region", { name: "Experiments" });
    // The stage is a column of the comparison, not a separate stepper.
    expect(within(progress).queryByRole("list", { name: "Stages reached" })).toBeNull();
    const table = within(progress).getByRole("table", { name: "Candidate comparison" });
    expect(within(table).getAllByText("Screening")).toHaveLength(2);
    // Tracked parameters in their declared order, then any other measured one by name.
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((header) => header.textContent);
    expect(headers.slice(headers.indexOf("Rationale") + 1, -2)).toEqual([
      "zx90_gate_time",
      "zx90_gate_fidelity",
      "cr_amplitude",
      "x90_gate_fidelity",
    ]);
    expect(within(table).getByText("256.0 ns")).toBeTruthy();
    expect(within(table).getByText("0.9900 ± 0.0020")).toBeTruthy();
    // A reported zero uncertainty is shown, not hidden as missing.
    expect(within(table).getByText("0.9980 ± 0.0")).toBeTruthy();
    expect(within(table).getByText("adiabatic_safe_factor 0.75 → 0.8")).toBeTruthy();
    // What the task executed differs from the request, and it says so.
    expect(within(table).getByText(/Executed adiabatic_safe_factor 0.75/)).toBeTruthy();
    expect(within(table).getByText("No run carried it out")).toBeTruthy();
    expect(within(table).getByText("10.0 min")).toBeTruthy();
    // The rationale is a statement in its own column, apart from the measured values.
    const rationaleColumn = within(table)
      .getAllByRole("columnheader")
      .findIndex((header) => header.textContent === "Rationale");
    const firstRow = within(table).getAllByRole("row")[1];
    expect(within(firstRow).getAllByRole("cell")[rationaleColumn].textContent).toBe(
      "Latest validated chain",
    );
    const conclusion = within(progress).getByRole("group", { name: "Conclusion" });
    expect(within(conclusion).getByText("Keep baseline")).toBeTruthy();
    expect(within(conclusion).getByText("Agent statement")).toBeTruthy();
    expect(within(conclusion).getByText("c03 was not confirmed.")).toBeTruthy();
    const latest = within(progress).getByRole("group", { name: "Latest requested run" });
    expect(within(latest).getByText("Completed")).toBeTruthy();
    expect(within(latest).getByText("c03")).toBeTruthy();
    expect(within(latest).getByText("Not the recommended candidate incumbent")).toBeTruthy();
    // Requested and finished are separate facts; a run without an end is not shown finished.
    expect(within(latest).getByText("Requested")).toBeTruthy();
    expect(within(latest).getByText("Finished").nextElementSibling?.textContent).toBe("—");
    // A completed run is never presented as the hardware state.
    expect(within(latest).getByText("Hardware state is not tracked")).toBeTruthy();
    expect(latest.textContent).not.toMatch(/last state the session wrote|wrote its results/);
    const link = within(table).getAllByRole("link", { name: "Execution" })[0];
    expect(link.getAttribute("href")).toBe("/execution/64Qv3/exec-9?project=lab-a");
    expect(screen.getByTestId("calibration-audit").getAttribute("data-project")).toBe("lab-a");
    await expectNoA11yViolations();
  });

  it("reports a refused latest request as never run, not as a write", async () => {
    state.detail = {
      ...DETAIL,
      experiments: [],
      recommendation: null,
      latest_requested_run: {
        calibration_run_id: "cpr-10",
        requested_at: "2026-11-23T00:40:00Z",
        dispatch_status: "rejected",
        execution_outcome: "refused",
        candidate_id: null,
        execution_ids: [],
        candidate_is_recommended: null,
        missing: [],
      },
    };
    await renderPage();
    const latest = screen.getByRole("group", { name: "Latest requested run" });
    expect(within(latest).getByText("Refused, never ran")).toBeTruthy();
    expect(within(latest).getByText("No candidate")).toBeTruthy();
    expect(within(latest).queryByText(/recommended candidate/)).toBeNull();
  });

  it("keeps the requested and finished times of the latest run apart", async () => {
    state.detail = {
      ...DETAIL,
      experiments: [],
      recommendation: null,
      latest_requested_run: {
        calibration_run_id: "cpr-11",
        requested_at: "2026-11-23T00:40:00Z",
        finished_at: "2026-11-23T02:15:00Z",
        dispatch_status: "dispatched",
        execution_outcome: "partial",
        candidate_id: "c05",
        execution_ids: ["exec-11"],
        candidate_is_recommended: false,
        missing: [],
      },
    };
    await renderPage();
    const latest = screen.getByRole("group", { name: "Latest requested run" });
    const requested = within(latest).getByText("Requested").nextElementSibling?.textContent;
    const finished = within(latest).getByText("Finished").nextElementSibling?.textContent;
    expect(requested).toBe(formatDateTime("2026-11-23T00:40:00Z"));
    expect(finished).toBe(formatDateTime("2026-11-23T02:15:00Z"));
    expect(requested).not.toBe(finished);
    expect(within(latest).getByText("Partly completed")).toBeTruthy();
    // No recommendation names the other candidate, so the mismatch stays generic.
    expect(within(latest).getByText("Not the recommended candidate")).toBeTruthy();
  });

  it.each([
    ["running", "Not finished"],
    ["unknown", "Unknown"],
  ])("shows the finish state for a %s latest run", async (outcome, finishedLabel) => {
    state.detail = {
      ...DETAIL,
      experiments: [],
      recommendation: null,
      latest_requested_run: {
        calibration_run_id: "cpr-12",
        requested_at: "2026-11-23T00:40:00Z",
        dispatch_status: outcome === "unknown" ? "unknown" : "dispatched",
        execution_outcome: outcome,
        candidate_id: "c06",
        execution_ids: ["exec-12"],
        candidate_is_recommended: true,
        missing: [],
      },
    };
    await renderPage();
    const latest = screen.getByRole("group", { name: "Latest requested run" });
    expect(within(latest).getByText("Finished").nextElementSibling?.textContent).toBe(
      finishedLabel,
    );
    expect(within(latest).queryByText(/recommended candidate/)).toBeNull();
  });

  it("never shows a conclusion that was not recorded", async () => {
    state.detail = {
      ...DETAIL,
      status: "closed",
      experiments: [],
      recommendation: null,
      latest_requested_run: null,
    };
    await renderPage();
    expect(screen.queryByRole("region", { name: "Experiments" })).toBeNull();
    expect(screen.queryByText(/Recommend|Keep baseline/)).toBeNull();
  });

  describe("place in the Execution area", () => {
    const crumbLinks = () =>
      within(screen.getByRole("navigation", { name: "Breadcrumb" }))
        .getAllByRole("link")
        .map((link) => [link.textContent, link.getAttribute("href")]);

    it("names the session by its objective, under Execution and the session list", async () => {
      await renderPage();
      expect(
        screen.getByRole("heading", { level: 1, name: "Bring up qubits 0 and 1" }),
      ).toBeTruthy();
      expect(screen.getByText("Calibration session")).toBeTruthy();
      // An old bookmark or chat link has no list to return to: the plain session list.
      expect(crumbLinks()).toEqual([
        ["Execution", "/execution?project=lab-a"],
        ["Calibration sessions", "/calibration-sessions?project=lab-a"],
      ]);
    });

    it("heads an automatic session with the workflow name it recorded", async () => {
      state.detail = { ...DETAIL, origin: "automatic", objective: "Workflow nightly_1q" };
      await renderPage();
      expect(screen.getByRole("heading", { level: 1, name: "Workflow nightly_1q" })).toBeTruthy();
      expect(screen.getByText("Automatic calibration session")).toBeTruthy();
    });

    it("links back to the session list with the filters and page it was opened from", async () => {
      await renderPage("chip=64Qv3&status=closed&origin=automatic&mine=true&page=2");
      expect(crumbLinks()).toEqual([
        ["Execution", "/execution?chip=64Qv3&project=lab-a"],
        [
          "Calibration sessions",
          "/calibration-sessions?chip=64Qv3&status=closed&origin=automatic&mine=true&page=2&project=lab-a",
        ],
      ]);
    });

    it("links back to the Executions list on its chip when opened from there", async () => {
      await renderPage("from=executions&chip=64Qv3");
      expect(crumbLinks()).toEqual([["Execution", "/execution?chip=64Qv3&project=lab-a"]]);
    });

    it("drops return values it does not know and keeps links on Execution-area routes", async () => {
      await renderPage(
        "from=https://evil.example&status=bogus&page=-4&mine=maybe&chip=//evil.example",
      );
      expect(crumbLinks()).toEqual([
        ["Execution", "/execution?chip=//evil.example&project=lab-a"],
        ["Calibration sessions", "/calibration-sessions?chip=//evil.example&project=lab-a"],
      ]);
    });

    it("keeps a long objective whole for reading below its clamped heading", async () => {
      const objective = `Bring up qubits ${"0-1 ".repeat(60)}\nthen check coherence`;
      state.detail = { ...DETAIL, objective };
      await renderPage();
      const heading = screen.getByRole("heading", { level: 1 });
      expect(heading.textContent).toBe(objective);
      expect(heading.className).toContain("line-clamp-3");
      expect(heading.className).toContain("wrap-anywhere");
      const fullObjective = screen
        .getAllByText(/then check coherence/)
        .find((el) => el.tagName === "P");
      expect(fullObjective?.className).toContain("whitespace-pre-wrap");
    });

    it("anchors each run so an execution's breadcrumbs can point at it", async () => {
      await renderPage();
      const [run] = screen.getAllByTestId("calibration-run");
      expect(run.id).toBe("run-cpr-1");
    });

    it("returns to the Executions day, flat list and page, also from its executions", async () => {
      await renderPage("from=executions&chip=64Qv3&date=20261120&flat=true&page=2&status=closed");
      // Only the Executions list's own filters travel; the session list's status does not.
      expect(crumbLinks()).toEqual([
        ["Execution", "/execution?chip=64Qv3&date=20261120&flat=true&page=2&project=lab-a"],
      ]);
      const runs = screen.getByRole("region", { name: "Runs" });
      expect(within(runs).getByRole("link", { name: "exec-1" }).getAttribute("href")).toBe(
        "/execution/64Qv3/exec-1?project=lab-a&date=20261120&flat=true&page=2",
      );
    });

    it("carries no Executions view to executions of another chip", async () => {
      await renderPage("from=executions&chip=OTHER&date=20261120&page=2");
      const runs = screen.getByRole("region", { name: "Runs" });
      expect(within(runs).getByRole("link", { name: "exec-1" }).getAttribute("href")).toBe(
        "/execution/64Qv3/exec-1?project=lab-a",
      );
    });

    it("keeps the Executions day and grouping out of the session list's return link", async () => {
      await renderPage("status=open&date=20261120&flat=true&page=3");
      expect(crumbLinks()).toEqual([
        ["Execution", "/execution?project=lab-a"],
        ["Calibration sessions", "/calibration-sessions?status=open&page=3&project=lab-a"],
      ]);
      // An execution opened from a session reached from the session list carries no view.
      const runs = screen.getByRole("region", { name: "Runs" });
      expect(within(runs).getByRole("link", { name: "exec-1" }).getAttribute("href")).toBe(
        "/execution/64Qv3/exec-1?project=lab-a",
      );
    });

    describe("a link to one run", () => {
      afterEach(() => window.history.replaceState(null, "", "/"));

      it("marks and scrolls to the run when the page lists it", async () => {
        const scrollIntoView = vi.spyOn(HTMLElement.prototype, "scrollIntoView");
        window.history.replaceState(null, "", "/calibration-sessions/cs-1#run-cpr-2");
        await renderPage();
        const [first, second] = screen.getAllByTestId("calibration-run");
        expect(second.getAttribute("aria-current")).toBe("location");
        expect(first.getAttribute("aria-current")).toBeNull();
        expect(scrollIntoView).toHaveBeenCalledTimes(1);
        scrollIntoView.mockRestore();
        expect(screen.queryByTestId("calibration-run-not-listed")).toBeNull();
      });

      it("says so when the run is not among the latest runs listed", async () => {
        window.history.replaceState(null, "", "/calibration-sessions/cs-1#run-cpr-old");
        state.detail = { ...DETAIL, run_total: 30 };
        await renderPage();
        expect(screen.getByTestId("calibration-run-not-listed").textContent).toBe(
          "Run cpr-old is not among the latest 2 runs listed here. Its executions stay on the Execution list.",
        );
        for (const run of screen.getAllByTestId("calibration-run")) {
          expect(run.getAttribute("aria-current")).toBeNull();
        }
      });
    });
  });
});

describe("CalibrationSessionPageContent Agent Triage", () => {
  afterEach(resetFeatures);

  const [first] = DETAIL.runs;
  const ended = {
    ...first,
    flow_end_state: "failed",
    run_progress: { ...first.run_progress, status: "failed" },
  };
  const triaged = {
    ...ended,
    triage: {
      config: { enabled: true, mode: "triage_only" },
      status: "completed",
      flagged_count: 3,
      flagged_qids: ["12", "14"],
      flagged_task_ids: ["spec-12", "chevron-12", "drag-14"],
      triggered_by: "alice",
      chat_session_id: "triage-cpr-1-abc",
      agent_session_id: null,
      summary: "## Triage Summary\n\n| Qubit | Classification |",
    },
  };

  it("shows a run's triage with its summary and opens its chat", async () => {
    state.detail = { ...DETAIL, runs: [triaged] };
    await renderPage();

    const panel = screen.getByTestId("run-triage");
    expect(within(panel).getByText("Triaged")).toBeInTheDocument();
    expect(within(panel).getByText("Read-only")).toBeInTheDocument();
    expect(within(panel).getByText("3 flagged on 12, 14")).toBeInTheDocument();
    expect(within(panel).getByTestId("markdown")).toHaveTextContent("## Triage Summary");
    fireEvent.click(within(panel).getByRole("button", { name: "Open triage chat" }));
    expect(state.openChat).toHaveBeenCalledWith("triage-cpr-1-abc");
    // The Agent is disabled, so no new triage is offered.
    expect(within(panel).queryByRole("button", { name: /Triage again/ })).toBeNull();
  });

  it("names whose chat holds a triage another user started, and its agent session", async () => {
    state.detail = {
      ...DETAIL,
      runs: [
        {
          ...triaged,
          triage: {
            ...triaged.triage,
            status: "failed",
            config: { enabled: true, mode: "auto_recover" },
            triggered_by: "bob",
            agent_session_id: "as-triage",
            summary: null,
            error: "User bob may no longer edit project lab-a",
          },
        },
      ],
    };
    await renderPage();

    const panel = screen.getByTestId("run-triage");
    expect(within(panel).getByText("Triage failed")).toBeInTheDocument();
    expect(within(panel).getByText("Auto-Recover")).toBeInTheDocument();
    expect(within(panel).getByText("Chat of bob")).toBeInTheDocument();
    expect(within(panel).queryByRole("button", { name: "Open triage chat" })).toBeNull();
    expect(within(panel).getByRole("link", { name: "Agent session" })).toHaveAttribute(
      "href",
      expect.stringContaining("as-triage"),
    );
    expect(
      within(panel).getByText("User bob may no longer edit project lab-a"),
    ).toBeInTheDocument();
  });

  it("disables the triage with the reason on a server without the Agent Runtime", async () => {
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    state.agentEnabled = true;
    state.detail = { ...DETAIL, runs: [ended] };
    await renderPage();

    const button = screen.getByRole("button", { name: "Run Triage" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("Docker Compose only.");
    expect(screen.getByText("Docker Compose only.")).toBeVisible();
  });

  it("offers a triage of an ended run when the Agent is enabled", async () => {
    state.agentEnabled = true;
    state.detail = { ...DETAIL, runs: [ended] };
    await renderPage();

    fireEvent.click(screen.getByRole("button", { name: "Run Triage" }));
    expect(state.triage).toHaveBeenCalledWith(
      { calibrationSessionId: "cs-1", runId: "cpr-1" },
      expect.any(Object),
    );
  });

  it("offers no triage of a run whose step failed while its flow run has not ended", async () => {
    state.agentEnabled = true;
    state.detail = {
      ...DETAIL,
      runs: [{ ...first, run_progress: { ...first.run_progress, status: "failed" } }],
    };
    await renderPage();

    expect(screen.queryByRole("button", { name: "Run Triage" })).toBeNull();
    expect(screen.queryByTestId("run-triage")).toBeNull();
  });

  it("offers no triage of a run still running or while the Agent is disabled", async () => {
    state.agentEnabled = true;
    await renderPage();
    expect(screen.queryByTestId("run-triage")).toBeNull();

    cleanup();
    state.agentEnabled = false;
    state.detail = { ...DETAIL, runs: [ended] };
    await renderPage();
    expect(screen.queryByTestId("run-triage")).toBeNull();
  });
});

describe("CalibrationSessionPageContent triage polling", () => {
  const [first] = DETAIL.runs;
  const interval = async (detail: Record<string, unknown>) => {
    await renderPage();
    expect(state.refetchInterval).not.toBeNull();
    return state.refetchInterval?.({ state: { data: { data: detail } } });
  };
  const withTriage = (status: string) => ({
    ...DETAIL,
    status: "closed",
    runs: [{ ...first, triage: { config: { enabled: true }, status } }],
  });

  it.each(["pending", "evaluating_gate", "running"])(
    "keeps reading a closed session while a triage is %s",
    async (status) => {
      expect(await interval(withTriage(status))).toBe(15_000);
    },
  );

  it.each(["skipped_clean", "completed", "failed"])(
    "stops reading a closed session once its triage is %s",
    async (status) => {
      expect(await interval(withTriage(status))).toBe(false);
    },
  );
});

describe("CalibrationSessionPageContent run workflow", () => {
  const [first, second] = DETAIL.runs;
  const latest = { ...second, dispatch_status: "dispatched" };
  const workflowButton = (run: HTMLElement) =>
    within(run).queryByRole("button", { name: "Planned workflow" });

  afterEach(() => {
    window.location.hash = "";
  });

  it("reads and opens only the latest run's workflow, and another one when asked", async () => {
    state.detail = { ...DETAIL, runs: [first, latest] };
    state.runDetails = {
      "cpr-1": { ...first, workflow_overview: workflowOverviewFixture() },
      "cpr-2": { ...latest, workflow_overview: workflowOverviewFixture() },
    };
    await renderPage();

    const [older, newer] = screen.getAllByTestId("calibration-run");
    expect(new Set(state.runRequests.map(({ runId }) => runId))).toEqual(new Set(["cpr-2"]));
    expect(state.runRequests[0]).toMatchObject({
      key: ["browse", "lab-a", "/calibration-sessions/cs-1/runs/cpr-2"],
      project: "lab-a",
    });
    expect(within(newer).getByRole("list", { name: "Workflow" })).toBeTruthy();
    expect(within(older).queryByRole("list", { name: "Workflow" })).toBeNull();
    expect(within(older).getByText("2. filter_by_status")).toBeTruthy();

    const toggle = workflowButton(older)!;
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(within(older).getByRole("list", { name: "Workflow" })).toBeTruthy();
    await expectNoA11yViolations();

    fireEvent.click(toggle);
    expect(within(older).queryByRole("list", { name: "Workflow" })).toBeNull();
  });

  it("opens the linked run's workflow instead of the latest", async () => {
    // happy-dom has no layout to scroll.
    Element.prototype.scrollIntoView = vi.fn();
    state.detail = { ...DETAIL, runs: [first, latest] };
    window.location.hash = "#run-cpr-1";
    await renderPage();
    expect(state.runRequests[state.runRequests.length - 1]?.runId).toBe("cpr-1");
    const [linked, other] = screen.getAllByTestId("calibration-run");
    expect(workflowButton(linked)).toHaveAttribute("aria-expanded", "true");
    expect(workflowButton(other)).toHaveAttribute("aria-expanded", "false");
  });

  it("counts what a filter passed beside its recorded step", async () => {
    const counts = { input_count: 4, eligible_count: 3, excluded_count: 1, pending_count: 0 };
    const progress = first.run_progress!;
    const steps = progress.steps.map((step) =>
      step.kind === "filter" ? { ...step, filter_result: counts } : step,
    );
    const run = { ...first, run_progress: { ...progress, steps } };
    state.detail = { ...DETAIL, runs: [run] };
    state.runDetails = { "cpr-1": { ...run, workflow_overview: null } };
    await renderPage();
    expect(screen.getByText("2. filter_by_status")).toHaveTextContent(
      "3 of 4 qubits passed · 1 excluded",
    );
  });

  it("keeps the recorded steps of a run without a stored workflow", async () => {
    state.detail = { ...DETAIL, runs: [first] };
    state.runDetails = { "cpr-1": { ...first, workflow_overview: null } };
    await renderPage();
    const [run] = screen.getAllByTestId("calibration-run");
    expect(within(run).getByText("2. filter_by_status")).toBeTruthy();
    expect(within(run).getByText("not reached")).toBeTruthy();
    expect(workflowButton(run)).toBeNull();
  });

  it("asks for no workflow of a single task or a refused run", async () => {
    state.detail = {
      ...DETAIL,
      runs: [
        { ...first, run_kind: "task" },
        { ...second, dispatch_status: "rejected" },
      ],
    };
    await renderPage();
    expect(state.runRequests).toEqual([]);
    expect(screen.queryByRole("button", { name: "Planned workflow" })).toBeNull();
  });
});

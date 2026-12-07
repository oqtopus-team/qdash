import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  AgentSessionGroupSummary,
  CalibrationSessionGroupSummary,
  ExecutionGroupItem,
  ExecutionResponseSummary,
} from "@/schemas";

import { AgentSessionGroupRow } from "@/components/features/execution/AgentSessionGroupRow";
import { CalibrationSessionGroupRow } from "@/components/features/execution/CalibrationSessionGroupRow";
import { pickActiveExecution } from "@/components/features/execution/useLiveElapsedTime";

vi.mock("next/link", () => ({
  default: ({ href, children, ...rest }: { href: string; children: React.ReactNode }) => (
    <a href={href} {...rest}>
      {children}
    </a>
  ),
}));

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-12-06T00:02:15Z"));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

function execution(fields: Partial<ExecutionResponseSummary> = {}): ExecutionResponseSummary {
  return {
    name: "exec",
    execution_id: "exec-1",
    status: "completed",
    start_at: "2026-12-06T00:00:00Z",
    elapsed_time: "0:01:00",
    tags: [],
    note: {},
    ...fields,
  };
}

const AGENT_SESSION: AgentSessionGroupSummary = {
  session_id: "session-1",
  project_id: "lab-a",
  chip_id: "chip-1",
  created_by: "alice",
  created_at: "2026-12-06T00:00:00Z",
  updated_at: "2026-12-06T00:00:00Z",
  expires_at: "2026-12-07T00:00:00Z",
  status: "active",
  stored_status: "active",
  qids: ["0"],
  allowed_tasks: ["CheckRabi"],
  autonomy: "auto",
  counts: {
    actions: 1,
    max_actions: 4,
    measurements: 2,
    pending_dispatch: 0,
    in_flight: 1,
    rejected_proposals: 0,
    open_interventions: 0,
    decisions: 0,
  },
  latest_activity_at: "2026-12-06T00:00:00Z",
};

function agentChildren(executions: ExecutionResponseSummary[]) {
  return executions.map((child, index) => ({
    action_id: `a${index + 1}`,
    sequence: index + 1,
    attempt: 1,
    in_filter: true,
    execution: child,
  }));
}

function renderAgentRow(executions: ExecutionResponseSummary[]) {
  const item: ExecutionGroupItem = {
    kind: "agent_session",
    agent_session: AGENT_SESSION,
    children: agentChildren(executions),
    children_total: executions.length,
    children_in_filter: executions.length,
    children_omitted: 0,
  };
  return render(
    <AgentSessionGroupRow
      item={item}
      projectId="lab-a"
      isExpanded={false}
      onToggle={() => {}}
      selectedExecutionId={null}
      isPanelOpen={false}
      onOpenExecution={() => {}}
      registerCard={() => {}}
      hasDayFilter={false}
    />,
  );
}

function calibrationSummary(running: number): CalibrationSessionGroupSummary {
  return {
    calibration_session_id: "cs-1",
    project_id: "lab-a",
    chip_id: "chip-1",
    objective: "Bring up qubit 0",
    status: "open",
    created_by: "alice",
    created_at: "2026-12-06T00:00:00Z",
    targets: ["0"],
    counts: {
      pipeline_runs: 1,
      agent_sessions: 1,
      executions: 2,
      executions_in_filter: 2,
      running,
      failed: 0,
    },
    first_activity_at: "2026-12-06T00:00:00Z",
    latest_activity_at: "2026-12-06T00:00:00Z",
  };
}

function renderCalibrationRow({
  running,
  runExecutions = [],
  agentExecutions = [],
}: {
  running: number;
  runExecutions?: ExecutionResponseSummary[];
  agentExecutions?: ExecutionResponseSummary[];
}) {
  const item: ExecutionGroupItem = {
    kind: "calibration_session",
    calibration_session: calibrationSummary(running),
    pipeline_runs: [
      {
        run_id: "cpr-1",
        dispatch_status: "dispatched",
        requested_by: "alice",
        requested_at: "2026-12-06T00:00:00Z",
        executions: runExecutions,
        executions_total: runExecutions.length,
        executions_in_filter: runExecutions.length,
      },
    ],
    nested_agent_sessions: [
      {
        agent_session: AGENT_SESSION,
        children: agentChildren(agentExecutions),
        children_total: agentExecutions.length,
        children_in_filter: agentExecutions.length,
        children_omitted: 0,
      },
    ],
  };
  return render(
    <CalibrationSessionGroupRow
      item={item}
      projectId="lab-a"
      expanded={new Set()}
      onToggle={() => {}}
      selectedExecutionId={null}
      isPanelOpen={false}
      onOpenExecution={() => {}}
      registerCard={() => {}}
      hasDayFilter={false}
    />,
  );
}

function tick() {
  act(() => {
    vi.advanceTimersByTime(1000);
  });
}

describe("pickActiveExecution", () => {
  it("prefers the most recently started running or cancelling execution", () => {
    const older = execution({
      execution_id: "older",
      status: "running",
      elapsed_time: null,
      start_at: "2026-12-06T00:00:00Z",
    });
    const newer = execution({
      execution_id: "newer",
      status: "cancelling",
      elapsed_time: null,
      start_at: "2026-12-06T00:01:00Z",
    });
    const scheduled = execution({
      execution_id: "scheduled",
      status: "scheduled",
      elapsed_time: null,
      start_at: "2026-12-06T00:02:00Z",
    });
    expect(pickActiveExecution([older, newer, scheduled])?.execution_id).toBe("newer");
  });

  it("ignores executions with a recorded duration or no valid start", () => {
    expect(
      pickActiveExecution([
        execution({ status: "running", elapsed_time: "0:00:10" }),
        execution({ status: "running", elapsed_time: null, start_at: "" }),
        execution({ status: "running", elapsed_time: null, start_at: "not a date" }),
      ]),
    ).toBeNull();
  });
});

describe("AgentSessionGroupRow elapsed time", () => {
  it.each([
    ["running", "Running"],
    ["cancelling", "Cancelling"],
  ])("counts up a %s child in the collapsed header", (status, label) => {
    renderAgentRow([execution(), execution({ execution_id: "e2", status, elapsed_time: null })]);
    expect(screen.getByRole("button", { expanded: false })).toHaveTextContent(`· ${label} 0:02:15`);

    tick();
    expect(screen.getByText(`· ${label} 0:02:16`)).toHaveClass("tabular-nums");
    expect(screen.getByText(`· ${label} 0:02:16`)).not.toHaveAttribute("aria-live");
  });

  it("shows nothing and starts no timer when no child is running", () => {
    renderAgentRow([
      execution(),
      execution({ execution_id: "e2", status: "scheduled", elapsed_time: null }),
    ]);
    expect(screen.queryByText(/· (Running|Cancelling) \d/)).toBeNull();
    expect(vi.getTimerCount()).toBe(0);
  });
});

describe("CalibrationSessionGroupRow elapsed time", () => {
  it("counts up a running pipeline step beside the running count", () => {
    renderCalibrationRow({
      running: 1,
      runExecutions: [execution({ status: "running", elapsed_time: null })],
    });
    expect(screen.getByText("· 1 running · 0:02:15")).toHaveClass("tabular-nums");

    tick();
    expect(screen.getByText("· 1 running · 0:02:16")).toBeInTheDocument();
  });

  it("counts up a running execution of a nested agent session while collapsed", () => {
    renderCalibrationRow({
      running: 1,
      agentExecutions: [
        execution({
          execution_id: "agent-exec",
          status: "running",
          elapsed_time: null,
          start_at: "2026-12-06T00:01:00Z",
        }),
      ],
    });
    expect(screen.getByText("· 1 running · 0:01:15")).toBeInTheDocument();

    tick();
    expect(screen.getByText("· 1 running · 0:01:16")).toBeInTheDocument();
  });

  it("labels a cancelling execution when the running count is zero", () => {
    renderCalibrationRow({
      running: 0,
      runExecutions: [execution({ status: "cancelling", elapsed_time: null })],
    });
    expect(screen.getByText("· Cancelling · 0:02:15")).toBeInTheDocument();
  });

  it("keeps the plain running count and starts no timer when nothing is counting up", () => {
    renderCalibrationRow({
      running: 1,
      runExecutions: [execution({ status: "scheduled", elapsed_time: null })],
    });
    const header = screen.getByRole("button", { expanded: false });
    expect(header).toHaveTextContent("· 1 running");
    expect(header).not.toHaveTextContent(/running · \d/);
    expect(vi.getTimerCount()).toBe(0);
  });
});

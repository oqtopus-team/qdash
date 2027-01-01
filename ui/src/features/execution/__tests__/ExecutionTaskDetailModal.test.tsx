import { cleanup, fireEvent, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { Task } from "@/schemas";
import type { ChipTaskRow } from "@/lib/utils/chipTaskRow";

import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { ExecutionTaskDetailModal } from "../ExecutionTaskDetailModal";

const investigate = vi.fn();
const taskResult = vi.hoisted(() => vi.fn());

vi.mock("@/hooks/useBrowseQueries", () => ({
  useBrowseTaskResult: (taskId: string, { enabled }: { enabled: boolean }) =>
    enabled ? taskResult(taskId) : { data: undefined, isLoading: false, isError: false },
}));

vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({ openMiniChat: vi.fn() }),
  useOptionalChatDock: () => ({ investigate }),
}));
vi.mock("@/features/task-history/ExecutionHistoryModalContent", () => ({
  ExecutionHistoryModalContent: ({ tasks, details }: { tasks: ReactNode; details: ReactNode }) => (
    <div>
      {tasks}
      {details}
    </div>
  ),
}));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/features/task-results/TaskResultFigure", () => ({
  TaskResultFigure: () => null,
}));
vi.mock("@/features/execution/DiagnoseTaskWithAi", () => ({
  DiagnoseTaskWithAi: (props: {
    qid: string;
    taskId: string;
    flagged: boolean;
    executionStatus?: string;
  }) => (
    <div data-testid="task-diagnosis">
      {`${props.qid}/${props.taskId}/${props.flagged}/${props.executionStatus}`}
    </div>
  ),
}));
vi.mock("@/features/evaluations/AskAiButton", () => ({ AskAiButton: () => null }));
vi.mock("@/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: () => null,
}));
vi.mock("@/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));

afterEach(() => {
  cleanup();
  investigate.mockClear();
  taskResult.mockReset();
});

function renderModal(tasks: (Task | ChipTaskRow)[], executionStatus = "completed") {
  renderWithRouter(
    <ExecutionTaskDetailModal
      isOpen
      chipId="64Q"
      executionId="exec-1"
      executionStatus={executionStatus}
      qid="3"
      tasks={tasks}
      onClose={() => {}}
    />,
    { url: "/execution/64Q/exec-1" },
  );
}

describe("ExecutionTaskDetailModal investigation", () => {
  it("investigates a failed task that never produced a task result", () => {
    renderModal([{ name: "CheckRabi", status: "failed", message: "KeyError: 'qubit_frequency'" }]);

    expect(screen.getByText("KeyError: 'qubit_frequency'")).not.toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Investigate with AI" }));

    expect(investigate).toHaveBeenCalledWith(
      { executionId: "exec-1", taskId: null, taskName: "CheckRabi", qid: "3", chipId: "64Q" },
      "mini",
    );
  });

  it("offers nothing for a task that did not fail", () => {
    renderModal([{ name: "CheckRabi", status: "completed", task_id: "t1", message: "done" }]);

    expect(screen.queryByRole("button", { name: "Investigate with AI" })).toBeNull();
  });
});

describe("ExecutionTaskDetailModal AI diagnosis", () => {
  it("offers a diagnosis of a task result that reported warnings", () => {
    renderModal([
      {
        name: "CheckQubitSpectroscopy",
        status: "completed",
        task_id: "t1",
        warnings: [{ code: "low_quality_level", message: "f01_quality_level=1 (<= 2)" }],
      },
    ]);

    expect(screen.getByTestId("task-diagnosis").textContent).toBe("3/t1/true/completed");
  });

  it("marks a clean result as having nothing to diagnose", () => {
    renderModal([{ name: "CheckRabi", status: "completed", task_id: "t1" }]);

    expect(screen.getByTestId("task-diagnosis").textContent).toBe("3/t1/false/completed");
  });

  it("passes the execution's status so a running execution is not diagnosed", () => {
    renderModal([{ name: "CheckRabi", status: "failed", task_id: "t1" }], "running");

    expect(screen.getByTestId("task-diagnosis").textContent).toBe("3/t1/true/running");
  });

  it("offers no diagnosis for a task without a task result", () => {
    renderModal([{ name: "CheckRabi", status: "failed", message: "boom" }]);

    expect(screen.queryByTestId("task-diagnosis")).toBeNull();
  });
});

describe("ExecutionTaskDetailModal task calls", () => {
  it("tells repeated calls of one task apart by their call id", () => {
    renderModal([
      {
        name: "CheckRamsey",
        status: "completed",
        task_id: "t1",
        invocation: { step_id: "ramsey", call_id: "ramsey_coarse" },
      },
      {
        name: "CheckRamsey",
        status: "failed",
        task_id: "t2",
        invocation: { step_id: "ramsey", call_id: "ramsey_fine" },
      },
    ]);

    // The selected run names its planned call as step.call.
    expect(screen.getByText("ramsey.ramsey_coarse")).not.toBeNull();
    expect(screen.queryByText("ramsey.ramsey_fine")).toBeNull();
  });
});

describe("ExecutionTaskDetailModal repeated runs", () => {
  /** The qualifier under each task in the list, in list order. */
  function listQualifiers(): (string | null)[] {
    return screen
      .getAllByRole("button", { name: /#\d+$/ })
      .map((row) => row.querySelector(".font-mono")?.textContent ?? null);
  }

  it("names repeated runs of one call by their step in the task list", async () => {
    renderModal([
      {
        name: "CheckT1",
        status: "completed",
        task_id: "t1",
        invocation: { step_id: "pre_check", call_id: "CheckT1" },
      },
      {
        name: "CheckRabi",
        status: "completed",
        task_id: "t2",
        invocation: { step_id: "calibrate", call_id: "CheckRabi" },
      },
      {
        name: "CheckT1",
        status: "completed",
        task_id: "t3",
        invocation: { step_id: "post_check", call_id: "CheckT1" },
      },
    ]);

    // A task that runs once needs no step to tell it apart.
    expect(listQualifiers()).toEqual(["pre_check", null, "post_check"]);
    await expectNoA11yViolations();
  });

  it("keeps the step of a call id shared across steps", () => {
    renderModal([
      {
        name: "CheckRamsey",
        status: "completed",
        task_id: "t1",
        invocation: { step_id: "step1", call_id: "ramsey_fine" },
      },
      {
        name: "CheckRamsey",
        status: "completed",
        task_id: "t2",
        invocation: { step_id: "step2", call_id: "ramsey_fine" },
      },
    ]);

    expect(listQualifiers()).toEqual(["step1.ramsey_fine", "step2.ramsey_fine"]);
  });

  it("numbers the same planned call run twice", () => {
    renderModal([
      {
        name: "CheckT1",
        status: "completed",
        task_id: "t1",
        invocation: { step_id: "pre_check", call_id: "CheckT1" },
      },
      {
        name: "CheckT1",
        status: "completed",
        task_id: "t2",
        invocation: { step_id: "pre_check", call_id: "CheckT1" },
      },
      {
        name: "CheckT1",
        status: "completed",
        task_id: "t3",
        invocation: { step_id: "post_check", call_id: "CheckT1" },
      },
    ]);

    expect(listQualifiers()).toEqual(["pre_check #1", "pre_check #2", "post_check"]);
  });

  it("numbers repeated runs recorded without a planned call", () => {
    renderModal([
      { name: "CheckT1", status: "completed", task_id: "t1", qid: "3" },
      { name: "CheckT1", status: "completed", task_id: "t2", qid: "3" },
    ]);

    expect(listQualifiers()).toEqual(["#1", "#2"]);
  });
});

describe("ExecutionTaskDetailModal quality warnings", () => {
  it("flags a warned task in the list and explains its warnings", () => {
    renderModal([
      {
        name: "CheckQubitSpectroscopy",
        status: "completed",
        task_id: "t1",
        warnings: [{ code: "amplitude_saturated", message: "Amplitude hit the upper bound" }],
      },
    ]);

    expect(screen.getByRole("img", { name: "1 quality warning" })).not.toBeNull();
    const panel = screen.getByRole("region", { name: "Quality warnings" });
    expect(panel.textContent).toContain("amplitude_saturated");
    expect(panel.textContent).toContain("Amplitude hit the upper bound");
  });

  it("adds nothing for a clean task", () => {
    renderModal([{ name: "CheckRabi", status: "completed", task_id: "t1", warnings: [] }]);

    expect(screen.queryByRole("img", { name: /quality warning/ })).toBeNull();
    expect(screen.queryByRole("region", { name: "Quality warnings" })).toBeNull();
  });
});

describe("ExecutionTaskDetailModal summary rows", () => {
  const rows: ChipTaskRow[] = ["t1", "t2"].map((task_id) => ({
    task_id,
    name: "CheckT1",
    status: "completed",
    figure_count: 0,
  }));

  it("reads the parameters of the selected task only", () => {
    taskResult.mockImplementation((taskId: string) => ({
      data: { data: { status: "completed", output_parameters: { [`${taskId}_value`]: 1 } } },
      isLoading: false,
      isError: false,
    }));
    renderModal(rows);

    expect(screen.getByText("t1_value")).toBeInTheDocument();
    expect(taskResult).not.toHaveBeenCalledWith("t2");

    fireEvent.click(screen.getByRole("button", { name: /#2/ }));
    expect(screen.getByText("t2_value")).toBeInTheDocument();
    expect(screen.queryByText("t1_value")).toBeNull();
  });

  it("says when the parameters could not be read", () => {
    taskResult.mockReturnValue({ data: undefined, isLoading: false, isError: true });
    renderModal(rows);

    expect(screen.getByRole("alert")).toHaveTextContent("could not be loaded");
  });
});

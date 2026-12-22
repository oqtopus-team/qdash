import { cleanup, fireEvent, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { CouplingTaskHistoryModal } from "@/features/chip/modals/CouplingTaskHistoryModal";
import { TaskHistoryModal } from "@/features/chip/modals/TaskHistoryModal";
import { renderWithRouter } from "@/test/router";

const mocks = vi.hoisted(() => ({
  historyTask: {
    task_id: "task-1",
    name: "CheckRabi",
    status: "completed",
    execution_id: "exec-1",
    end_at: "2026-11-10T00:00:00Z",
  } as Record<string, unknown>,
  executionTasks: [] as Record<string, unknown>[],
}));

vi.mock("@/client/task-result/task-result", () => {
  const history = () => ({
    data: { data: { data: { [String(mocks.historyTask.task_id)]: mocks.historyTask } } },
    isLoading: false,
    isError: false,
  });
  return { useGetQubitTaskHistory: history, useGetCouplingTaskHistory: history };
});
vi.mock("@/client/execution/execution", () => ({
  useGetExecution: () => ({ data: { data: { task: mocks.executionTasks } }, isLoading: false }),
}));
vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({ focusTaskChat: vi.fn(), openMiniChat: vi.fn() }),
}));
vi.mock("@/hooks/useManualOverrides", () => ({ useManualOverrides: () => ({}) }));
// Render each column once instead of the mobile and desktop copies.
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
vi.mock("@/features/chip/TaskArtifactDownloads", () => ({
  TaskArtifactDownloads: () => null,
}));
vi.mock("@/features/metrics/ParametersTable", () => ({ ParametersTable: () => null }));
vi.mock("@/features/provenance/ParameterLineageDialog", () => ({
  LineageButton: ({ children }: { children: ReactNode }) => <span>{children}</span>,
}));
// Stands in for the evaluations panel's button that opens the chat about this result.
vi.mock("@/features/evaluations/TaskResultEvaluations", () => ({
  TaskResultEvaluations: ({ onChat }: { onChat?: () => void }) =>
    onChat ? (
      <button type="button" onClick={onChat}>
        Discuss result
      </button>
    ) : null,
}));
vi.mock("@/features/forum/TaskResultThreads", () => ({ TaskResultThreads: () => null }));
vi.mock("@/features/metrics/TaskResultMemo", () => ({ TaskResultMemo: () => null }));
vi.mock("@/features/chat/DockedChatPanel", () => ({
  DockedChatPanel: ({ onClose }: { onClose: () => void }) => (
    <aside aria-label="Agent">
      <button type="button" onClick={onClose}>
        Close chat
      </button>
    </aside>
  ),
}));

const TARGETS = [
  {
    kind: "qubit",
    targetId: "3",
    renderModal: () =>
      renderWithRouter(
        <TaskHistoryModal chipId="64Q" qid="3" taskName="CheckRabi" isOpen onClose={vi.fn()} />,
      ),
  },
  {
    kind: "coupling",
    targetId: "0-1",
    renderModal: () =>
      renderWithRouter(
        <CouplingTaskHistoryModal
          chipId="64Q"
          couplingId="0-1"
          taskName="CheckRabi"
          isOpen
          onClose={vi.fn()}
        />,
      ),
  },
] as const;

function isHighlighted(text: string): boolean {
  return screen.getByText(text).closest("button")!.className.includes("bg-secondary ");
}

afterEach(() => {
  cleanup();
  mocks.historyTask.task_id = "task-1";
});

describe("task history modals", () => {
  it("opens the qubit task result with client-side routing", () => {
    mocks.executionTasks = [{ ...mocks.historyTask, qid: "3" }];
    const { navigate } = TARGETS[0].renderModal();
    const link = screen.getByRole("link", { name: "task-1" });

    expect(link.getAttribute("href")).toBe("/task-results/task-1");
    // The router takes the click instead of letting the browser load the page.
    expect(fireEvent.click(link)).toBe(false);
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ to: "/task-results/task-1" }));
  });

  it("opens the coupling task result with a full page load", () => {
    mocks.executionTasks = [{ ...mocks.historyTask, qid: "0-1" }];
    const { navigate } = TARGETS[1].renderModal();
    const link = screen.getByRole("link", { name: "task-1" });

    expect(link.getAttribute("href")).toBe("/task-results/task-1");
    expect(fireEvent.click(link)).toBe(true);
    expect(navigate).not.toHaveBeenCalled();
  });

  it.each(TARGETS)(
    "highlights every $kind task sharing the selected task ID",
    ({ targetId, renderModal }) => {
      mocks.executionTasks = [
        { task_id: "task-1", name: "CheckRabi", status: "completed", qid: targetId },
        { task_id: "task-1", name: "CheckT1", status: "completed", qid: targetId },
        { task_id: "task-2", name: "CheckT2", status: "completed", qid: targetId },
      ];
      renderModal();

      expect([isHighlighted("CheckT1"), isHighlighted("CheckT2")]).toEqual([true, false]);
    },
  );

  it.each(TARGETS)(
    "highlights every $kind task without an ID when the selection has none",
    ({ targetId, renderModal }) => {
      mocks.historyTask.task_id = undefined;
      mocks.executionTasks = [
        { name: "CheckRabi", status: "completed", qid: targetId },
        { name: "CheckT1", status: "completed", qid: targetId },
        { task_id: "task-2", name: "CheckT2", status: "completed", qid: targetId },
      ];
      renderModal();

      expect([isHighlighted("CheckT1"), isHighlighted("CheckT2")]).toEqual([true, false]);
    },
  );
});

describe("the qubit task history chat", () => {
  it("loads the docked chat only when the result's chat opens", async () => {
    mocks.executionTasks = [{ ...mocks.historyTask, qid: "3" }];
    TARGETS[0].renderModal();
    expect(screen.queryByRole("complementary", { name: "Agent" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Discuss result" }));

    expect(await screen.findByRole("complementary", { name: "Agent" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Close chat" }));
    expect(screen.queryByRole("complementary", { name: "Agent" })).toBeNull();
  });
});

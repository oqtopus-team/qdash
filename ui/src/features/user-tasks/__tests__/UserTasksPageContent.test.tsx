import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { UserTasksPageContent } from "../UserTasksPageContent";

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  detail: vi.fn(),
  update: vi.fn(),
  remove: vi.fn(),
  canEdit: true,
}));

vi.mock("@/client/user-task/user-task", () => ({
  useListUserTasks: mocks.list,
  useGetUserTask: mocks.detail,
  useUpdateUserTask: () => ({ mutate: mocks.update, isPending: false }),
  useDeleteUserTask: () => ({ mutate: mocks.remove, isPending: false }),
}));
vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ canEdit: mocks.canEdit }),
}));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn() }),
}));

const summary = {
  backend: "qubex",
  class_name: "LabProbe",
  created_at: "2026-12-01T00:00:00Z",
  created_by: "alice",
  description: "Probe the lab setup.",
  enabled: true,
  revision: 2,
  task_name: "LabProbe",
  task_type: "qubit",
  updated_at: "2026-12-02T00:00:00Z",
  updated_by: "bob",
};
const detail = {
  ...summary,
  documentation: null,
  input_parameters: { qubit_frequency: { unit: "GHz" } },
  output_parameters: ["probe_signal"],
  run_parameters: { shots: { value: 128 } },
  source: 'class LabProbe(BaseTask):\n    name = "LabProbe"\n',
};
const disabled = { ...summary, class_name: "Other", enabled: false, task_name: "Other" };

beforeEach(() => {
  mocks.canEdit = true;
  mocks.list.mockReturnValue({ data: { data: { tasks: [summary, disabled], total: 2 } } });
  mocks.detail.mockImplementation((_backend: string, taskName: string) => ({
    data: { data: taskName === "LabProbe" ? detail : { ...detail, ...disabled } },
  }));
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderPage() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <UserTasksPageContent />
    </QueryClientProvider>,
  );
}

describe("project tasks page", () => {
  it("shows the first task's source, revision, and parameters", async () => {
    renderPage();

    const nav = screen.getByRole("navigation", { name: "Project tasks" });
    expect(
      within(nav)
        .getAllByRole("button")
        .map((button) => button.textContent),
    ).toEqual(["LabProbequbexEnabled", "OtherqubexDisabled"]);
    expect(screen.getByRole("heading", { name: "LabProbe" })).toBeInTheDocument();
    expect(screen.getByText("Revision 2")).toBeInTheDocument();
    expect(screen.getByText("qubit_frequency")).toBeInTheDocument();
    expect(screen.getByText("shots")).toBeInTheDocument();
    expect(screen.getByText("probe_signal")).toBeInTheDocument();
    expect(document.querySelector("pre code")?.textContent).toBe(detail.source);
    await expectNoA11yViolations();
  });

  it("opens the task a member selects", () => {
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: /Other/ }));

    expect(screen.getByRole("heading", { name: "Other" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Enabled" })).not.toBeChecked();
  });

  it("disables a task", () => {
    renderPage();

    fireEvent.click(screen.getByRole("checkbox", { name: "Enabled" }));

    expect(mocks.update).toHaveBeenCalledWith({
      backend: "qubex",
      taskName: "LabProbe",
      data: { enabled: false },
    });
  });

  it("deletes a task after confirmation", async () => {
    renderPage();

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = await screen.findByRole("dialog", { name: "Delete LabProbe?" });
    await expectNoA11yViolations(dialog);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    expect(mocks.remove).toHaveBeenCalledWith(
      { backend: "qubex", taskName: "LabProbe" },
      expect.objectContaining({ onSuccess: expect.any(Function) }),
    );
  });

  it("lets viewers read but not change tasks", () => {
    mocks.canEdit = false;
    renderPage();

    expect(screen.getByRole("checkbox", { name: "Enabled" })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
  });

  it("explains how to register the first task", async () => {
    mocks.list.mockReturnValue({ data: { data: { tasks: [], total: 0 } } });
    renderPage();

    expect(screen.getByText("No project tasks yet")).toBeInTheDocument();
    await expectNoA11yViolations();
  });
});

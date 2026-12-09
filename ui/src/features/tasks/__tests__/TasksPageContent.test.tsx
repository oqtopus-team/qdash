import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import { TASKS_SEARCH_DEFAULTS, tasksSearchSchema } from "@/hooks/url-state/useTasksUrlState";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderAtRoute } from "@/test/router";

import { TasksPageContent } from "../TasksPageContent";

const mocks = vi.hoisted(() => ({ source: vi.fn(), workbench: vi.fn(), tasks: vi.fn() }));
vi.mock("@/client/task/task", () => ({ useGetTaskResult: mocks.source }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({}) }));
vi.mock("@/client/task-file/task-file", () => ({
  getTaskFileSettings: async () => ({ data: { default_backend: "qubex" } }),
  listTaskFileBackends: async () => ({ data: { backends: [{ name: "qubex" }] } }),
  listTaskInfo: mocks.tasks,
}));
vi.mock("../TaskWorkbench", () => ({
  TaskWorkbench: (props: unknown) => {
    mocks.workbench(props);
    return <div>Shared workbench</div>;
  },
}));

const currentTask = {
  name: "CheckRabi",
  enabled: true,
  run_parameters: { shots: { value: 100, value_type: "int" } },
};
const source = { task_id: "old-result", task_name: "CheckRabi", run_parameters: { removed: 42 } };

beforeEach(() => {
  mocks.source.mockReturnValue({ data: { data: source } });
  mocks.tasks.mockResolvedValue({ data: { tasks: [currentTask] } });
});
afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderPage(search: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return renderAtRoute(
    <QueryClientProvider client={client}>
      <TasksPageContent />
    </QueryClientProvider>,
    {
      url: `/tasks${search}`,
      path: "/tasks",
      validateSearch: tasksSearchSchema,
      searchDefaults: TASKS_SEARCH_DEFAULTS,
    },
  );
}

function renderSource() {
  return renderPage("?sourceTaskId=old-result&backend=qubex");
}

describe("tasks catalog", () => {
  it("opens the default backend and first task, replacing the URL's entry", async () => {
    const { urlUpdates } = await renderPage("?project=lab-a");
    await screen.findByText("Shared workbench");
    expect(urlUpdates).toEqual([
      { searchStr: "?project=lab-a&backend=qubex", history: "replace" },
      { searchStr: "?project=lab-a&backend=qubex&task=CheckRabi", history: "replace" },
    ]);
  });

  it("forgets the started execution when another task is picked", async () => {
    mocks.tasks.mockResolvedValue({
      data: { tasks: [currentTask, { ...currentTask, name: "CheckT1" }] },
    });
    const { urlUpdates } = await renderPage(
      "?backend=qubex&task=CheckRabi&execution=exec-1&executionChip=chip-1&executionTarget=0",
    );
    fireEvent.click(await screen.findByRole("button", { name: "CheckT1" }));
    await waitFor(() =>
      expect(urlUpdates).toEqual([
        { searchStr: "?backend=qubex&task=CheckT1", history: "replace" },
      ]),
    );
    await waitFor(() =>
      expect(mocks.workbench).toHaveBeenLastCalledWith(
        expect.objectContaining({ task: expect.objectContaining({ name: "CheckT1" }) }),
      ),
    );
  });
});

describe("tasks re-execution entry", () => {
  it("uses the current catalog definition and passes historical values separately", async () => {
    await renderSource();
    await screen.findByText("Shared workbench");
    expect(mocks.workbench).toHaveBeenCalledWith(
      expect.objectContaining({
        task: currentTask,
        sourceTask: source,
        backend: "qubex",
      }),
    );
    expect(mocks.tasks).toHaveBeenCalledWith(expect.objectContaining({ backend: "qubex" }));
  });
  it("does not construct a historical form or select another task when the current task is missing", async () => {
    mocks.tasks.mockResolvedValue({ data: { tasks: [{ ...currentTask, name: "DifferentTask" }] } });
    await renderSource();
    await waitFor(() =>
      expect(screen.getByRole("status")).toHaveTextContent(
        "not available in the current qubex catalog",
      ),
    );
    expect(mocks.workbench).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });
  it("waits for the current definition before exposing a form", async () => {
    mocks.tasks.mockReturnValue(new Promise(() => {}));
    await renderSource();
    await screen.findByText("Loading current task definition…");
    expect(mocks.workbench).not.toHaveBeenCalled();
  });
  it("does not expose a runnable form while the source is loading", async () => {
    mocks.source.mockReturnValue({ isLoading: true });
    await renderSource();
    expect(screen.getByRole("status")).toHaveTextContent("Loading source task");
    expect(mocks.workbench).not.toHaveBeenCalled();
  });
  it("does not fall back to a different task when the source is inaccessible", async () => {
    mocks.source.mockReturnValue({ error: new Error("Not found") });
    await renderSource();
    expect(screen.getByText("Unable to load the source task result.")).toBeTruthy();
    expect(mocks.workbench).not.toHaveBeenCalled();
  });
});

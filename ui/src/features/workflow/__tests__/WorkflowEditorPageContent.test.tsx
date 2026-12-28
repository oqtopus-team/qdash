import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { useEffect, useRef, type ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  PROJECT_STORAGE_KEY,
  deferred,
  storeJourney,
  storedJourney,
} from "@/features/first-calibration/__tests__/journeyTestUtils";
import { WorkflowEditorPageContent } from "@/features/workflow/WorkflowEditorPageContent";
import { deleteFlow, saveFlow } from "@/client/flow/flow";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";
import {
  createFakeEditor,
  createFakeMonaco,
  deferred as deferredValue,
} from "@/lib/__tests__/fakeMonaco";

const mocks = vi.hoisted(() => ({
  monaco: {
    KeyMod: { CtrlCmd: 2048, Alt: 512 },
    KeyCode: { KeyS: 49, KeyZ: 56 },
    editor: { remeasureFonts: () => undefined, EditorOption: { minimap: 81 } },
  },
  // Commands the mounted editor registered, such as Cmd/Ctrl+S, by keybinding.
  editorCommands: new Map<number, () => void>(),
  // Format tests: extra editor members (a model and Format Document) and Monaco's languages.
  editorExtras: null as null | ((onChange?: (value?: string) => void) => object),
  monacoLanguages: undefined as unknown,
  formatSource: vi.fn(),
  executeFlow: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  toastWarning: vi.fn(),
  projectId: "project-1",
  disabledReason: null as string | null,
  // Saved source per workflow, when a test changes it from the default.
  flowCode: {} as Record<string, string>,
  // Workflows whose source fails to load.
  failingFlows: new Set<string>(),
  // Workflows that load as archived.
  archivedFlows: new Set<string>(),
  // Saved target backend per workflow, when a test sets one.
  flowBackends: {} as Record<string, string>,
  getFlow: vi.fn(),
  archiveFlow: vi.fn(),
  // The page the editor registered with the chat dock, to send it proposed edits.
  chatPage: null as null | { applyCode?: (code: string) => void | boolean },
}));

vi.mock("@/components/ui/MonacoEditor", () => ({
  MonacoEditor:
    /** Monaco stand-in: a text area that registers the editor commands on mount. */
    function MockEditor({
      value,
      onChange,
      onMount,
      options,
    }: {
      value?: string;
      onChange?: (value?: string) => void;
      onMount?: (editor: unknown, monaco: unknown) => void;
      options?: { readOnly?: boolean };
    }) {
      // The fake editor's edits reach the pane's latest onChange, as Monaco's do.
      const changeRef = useRef(onChange);
      useEffect(() => {
        changeRef.current = onChange;
      });
      useEffect(() => {
        onMount?.(
          {
            onDidDispose: () => undefined,
            onDidChangeCursorPosition: () => undefined,
            onDidChangeCursorSelection: () => undefined,
            updateOptions: () => undefined,
            addCommand: (keybinding: number, handler: () => void) =>
              mocks.editorCommands.set(keybinding, handler),
            focus: () => undefined,
            ...mocks.editorExtras?.((text) => changeRef.current?.(text)),
          },
          { ...mocks.monaco, languages: mocks.monacoLanguages },
        );
      }, [onMount]);
      return (
        <textarea
          data-testid="editor"
          aria-label="Code"
          value={value ?? ""}
          readOnly={options?.readOnly}
          onChange={(event) => onChange?.(event.target.value)}
        />
      );
    },
}));

vi.mock("react-resizable-panels", () => ({
  Panel: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  Group: ({ children }: { children?: ReactNode }) => <div>{children}</div>,
  Separator: () => <div />,
}));

vi.mock("@/features/workflow/FlowExplorer", () => ({
  FlowExplorer: ({
    currentName,
    onOpen,
  }: {
    currentName: string;
    onOpen: (name: string) => void;
  }) => (
    <div data-testid="explorer" data-current={currentName}>
      {["first_calibration", "other_flow", "third_flow"].map((flowName) => (
        <button key={flowName} type="button" onClick={() => onOpen(flowName)}>
          Explorer {flowName}
        </button>
      ))}
    </div>
  ),
}));
vi.mock("@/features/workflow/FlowSchedulePanel", () => ({
  FlowSchedulePanel: () => null,
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ username: "alice" }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: mocks.projectId, canEdit: true }),
}));

vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({
    registerPage: (page: { applyCode?: (code: string) => void | boolean }) => {
      mocks.chatPage = page;
      return () => undefined;
    },
    refreshPage: () => undefined,
  }),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({
    success: mocks.toastSuccess,
    error: mocks.toastError,
    warning: mocks.toastWarning,
  }),
}));

vi.mock("@/hooks/useExecutionAvailability", () => ({
  useExecutionAvailability: () => ({ disabledReason: mocks.disabledReason }),
}));

vi.mock("@/client/auth/auth", () => ({
  useGetCurrentUser: () => ({ data: { data: { username: "alice" } } }),
}));

vi.mock("@/client/agent/agent", () => ({
  useGetAgentConfig: () => ({ data: { data: { enabled: false } } }),
}));

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: { data: { chips: [{ chip_id: "chip-a", size: 64 }] } },
  }),
}));

vi.mock("@/client/execution/execution", () => ({
  getGetExecutionLockStatusQueryKey: () => ["/executions/lock-status"],
  useCancelExecution: () => ({ mutate: vi.fn(), isPending: false }),
  useGetExecution: () => ({ data: undefined }),
  useGetExecutionLockStatus: () => ({ data: undefined }),
}));

// Each workflow has its own source and chip, so a pane showing or saving the wrong one shows.
const FLOW_CHIPS: Record<string, string> = {
  first_calibration: "chip-a",
  other_flow: "chip-b",
  third_flow: "chip-c",
};

mocks.getFlow.mockImplementation((flowName: string) =>
  mocks.failingFlows.has(flowName)
    ? Promise.reject(new Error("source file missing"))
    : Promise.resolve({
        data: {
          name: flowName,
          description: "",
          code:
            mocks.flowCode[flowName] ??
            (flowName === "first_calibration" ? "from prefect import flow\n" : `# ${flowName}\n`),
          flow_function_name: flowName,
          chip_id: FLOW_CHIPS[flowName] ?? "chip-a",
          default_parameters: { username: "alice", chip_id: FLOW_CHIPS[flowName] ?? "chip-a" },
          default_run_parameters: {},
          tags: [],
          folder: "",
          is_archived: mocks.archivedFlows.has(flowName),
          archived_at: mocks.archivedFlows.has(flowName) ? "2026-10-03T00:00:00Z" : null,
          backend: mocks.flowBackends[flowName] ?? null,
        },
      }),
);

// The reconciled backend list: a plugin backend, and a configured and a project-only backend
// that have no task catalog.
vi.mock("@/client/backend/backend", () => ({
  useListBackends: () => ({
    data: {
      data: {
        default_backend: "qubex",
        backends: [
          { name: "qubex", display_name: "Qubex", source: "plugin", is_default: true },
          { name: "lab_rig", display_name: "lab_rig", source: "configured", is_default: false },
          { name: "old_sim", display_name: "old_sim", source: "database", is_default: false },
        ],
      },
    },
  }),
}));

vi.mock("@/client/flow/flow", () => ({
  getFlow: (flowName: string) => mocks.getFlow(flowName),
  getListFlowsQueryKey: () => ["/flows"],
  saveFlow: vi.fn(),
  deleteFlow: vi.fn(),
  executeFlow: mocks.executeFlow,
  archiveFlow: (flowName: string, body: { archived: boolean }) => mocks.archiveFlow(flowName, body),
  useListFlows: () => ({ data: { data: { flows: [] } } }),
  listFlowSchedules: () => Promise.resolve({ data: { schedules: [] } }),
  formatFlowSource: (body: { source: string }) =>
    Promise.resolve(mocks.formatSource(body)).then((data) => ({ data })),
}));

// An Axios error carrying an API error body, as the client rejects with.
function serverError(data: unknown) {
  return Object.assign(new Error("Request failed with status code 500"), {
    response: { status: 500, data },
  });
}

function renderEditor() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const page = () => (
    <QueryClientProvider client={client}>
      <WorkflowEditorPageContent name="first_calibration" />
    </QueryClientProvider>
  );
  const view = renderWithRouter(page(), { url: "/workflow/first_calibration" });
  return { client, navigate: view.navigate, rerender: () => view.rerender(page()) };
}

async function confirmExecute() {
  const header = await screen.findByTitle("Execute Flow");
  fireEvent.click(header);
  const dialog = screen.getByRole("heading", { name: "Execute Flow" }).closest("div.bg-base-100");
  const scope = dialog instanceof HTMLElement ? within(dialog) : screen;
  const confirm = scope
    .getAllByRole("button", { name: "Execute" })
    .find(
      (button) =>
        button.getAttribute("data-coachmark") === "flow-execute-confirm" && button !== header,
    );
  if (!confirm) throw new Error("Execute confirmation button not found");
  await act(async () => {
    fireEvent.click(confirm);
  });
}

describe("WorkflowEditorPageContent run callbacks", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
    const atRun = { chipId: "chip-a", flowName: "first_calibration" };
    storeJourney("project-1", atRun);
    storeJourney("project-2", atRun);
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("reports a confirmed run to the guide of the same project", async () => {
    mocks.executeFlow.mockResolvedValue({
      data: { execution_id: "20261105-001", flow_run_id: "run-1" },
    });
    const { navigate } = renderEditor();

    await confirmExecute();

    await waitFor(() => expect(storedJourney("project-1").executionId).toBe("20261105-001"));
    expect(mocks.executeFlow).toHaveBeenCalledWith(
      "first_calibration",
      expect.objectContaining({
        parameters: expect.objectContaining({ chip_id: "chip-a" }),
        // A run on a known chip is recorded under a key, so a resent request replays it.
        idempotency_key: expect.any(String),
      }),
    );
    expect(storedJourney("project-1").executionId).toBe("20261105-001");
    expect(mocks.toastSuccess).toHaveBeenCalled();
    // The guide's run opens on its execution page, once, without a banner click.
    expect(navigate).toHaveBeenCalledTimes(1);
    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ href: "/execution/chip-a/20261105-001" }),
    );
  });

  it("sends no key for a run without a chip, which QDash cannot record before launch", async () => {
    FLOW_CHIPS.first_calibration = "";
    try {
      mocks.executeFlow.mockResolvedValue({
        data: { execution_id: "20261105-009", flow_run_id: "run-9" },
      });
      renderEditor();

      await confirmExecute();

      await waitFor(() => expect(mocks.executeFlow).toHaveBeenCalledTimes(1));
      const [, body] = mocks.executeFlow.mock.calls[0];
      expect(body).not.toHaveProperty("idempotency_key");
    } finally {
      FLOW_CHIPS.first_calibration = "chip-a";
    }
  });

  it("offers a link to the open workflow in its header", async () => {
    renderEditor();
    await screen.findByTitle("Execute Flow");
    expect(screen.getByRole("button", { name: "Copy link" })).toBeInTheDocument();
  });

  it("marks Execute ready for the guide only while it can start a run", async () => {
    mocks.disabledReason = "Checking hardware availability…";
    const view = renderEditor();
    const execute = await screen.findByTitle("Checking hardware availability…");
    expect(execute).toHaveAttribute("data-coachmark", "flow-execute");
    expect(execute).not.toHaveAttribute("data-coachmark-ready");
    expect(execute).toBeDisabled();
    expect(execute).toHaveAccessibleDescription("Checking hardware availability…");
    expect(screen.getByRole("status")).toHaveTextContent("Checking hardware availability…");

    mocks.disabledReason = null;
    view.rerender();
    expect(await screen.findByTitle("Execute Flow")).toHaveAttribute(
      "data-coachmark-ready",
      "true",
    );
    // Mounting and re-rendering never start a run by themselves.
    expect(mocks.executeFlow).not.toHaveBeenCalled();
  });

  it("stays on the editor when starting the run fails", async () => {
    mocks.executeFlow.mockRejectedValue(new Error("deployment missing"));
    const { navigate } = renderEditor();

    await confirmExecute();

    expect(await screen.findByText(/Failed to execute flow/)).toBeInTheDocument();
    expect(storedJourney("project-1").executionId).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("records but does not navigate when the guide was paused while the run started", async () => {
    const pending = deferred<{
      data: { execution_id: string; flow_run_id: string };
    }>();
    mocks.executeFlow.mockReturnValue(pending.promise);
    const { navigate } = renderEditor();

    await confirmExecute();
    storeJourney("project-1", {
      chipId: "chip-a",
      flowName: "first_calibration",
      status: "paused",
    });
    await act(async () => {
      pending.resolve({
        data: { execution_id: "20261105-002", flow_run_id: "run-2" },
      });
      await pending.promise;
    });

    expect(mocks.toastSuccess).toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("keeps a run outside the guide on the editor", async () => {
    // The guide follows another flow; this run is ordinary editor work.
    storeJourney("project-1", { chipId: "chip-a", flowName: "other_flow" });
    mocks.executeFlow.mockResolvedValue({
      data: { execution_id: "20261105-003", flow_run_id: "run-3" },
    });
    const { navigate } = renderEditor();

    await confirmExecute();

    await waitFor(() => expect(mocks.toastSuccess).toHaveBeenCalled());
    expect(storedJourney("project-1").executionId).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("ignores a run that answers after the user switched project", async () => {
    const pending = deferred<{
      data: { execution_id: string; flow_run_id: string };
    }>();
    mocks.executeFlow.mockReturnValue(pending.promise);
    const view = renderEditor();

    await confirmExecute();
    expect(mocks.executeFlow).toHaveBeenCalledTimes(1);

    // Same flow name, chip and execution id in the other project: only the context differs.
    mocks.projectId = "project-2";
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-2");
    view.rerender();
    await act(async () => {
      pending.resolve({
        data: { execution_id: "20261105-001", flow_run_id: "run-1" },
      });
      await pending.promise;
    });

    expect(storedJourney("project-1").executionId).toBeNull();
    expect(storedJourney("project-2").executionId).toBeNull();
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
  });
});

describe("WorkflowEditorPageContent execution help", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("opens and closes the help over the editor without saving or running the flow", async () => {
    const { navigate } = renderEditor();
    const editor = await screen.findByTestId("editor");
    // The header button and the mobile action menu both open the same dialog.
    const triggers = screen.getAllByRole("button", { name: "Execution help" });
    expect(triggers).toHaveLength(2);

    triggers[0].focus();
    fireEvent.click(triggers[0]);
    const dialog = screen.getByRole("dialog", { name: "Execution help" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "2Q CR groups" }));
    expect(within(dialog).getByRole("tabpanel")).toHaveTextContent(/max_parallel_ops/);
    await expectNoA11yViolations();

    fireEvent.keyDown(dialog, { key: "Escape" });

    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(triggers[0]).toHaveFocus());
    // The same editor instance stays mounted, so an unsaved draft survives.
    expect(screen.getByTestId("editor")).toBe(editor);
    expect(saveFlow).not.toHaveBeenCalled();
    expect(mocks.executeFlow).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("opens from the mobile action menu", async () => {
    renderEditor();
    await screen.findByTestId("editor");
    // Header, activity bar, and mobile action menu: every icon-only action needs a name.
    await expectNoA11yViolations();

    fireEvent.click(screen.getAllByRole("button", { name: "Execution help" })[1]);

    expect(screen.getByRole("dialog", { name: "Execution help" })).toBeInTheDocument();
  });
});

describe("WorkflowEditorPageContent split editor", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    // A save answers only in the project it was submitted in.
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
    vi.mocked(saveFlow).mockResolvedValue({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
    mocks.flowCode = {};
    mocks.failingFlows.clear();
  });

  const pane = (side: "Left" | "Right") => screen.getByRole("region", { name: new RegExp(side) });

  async function openSplitWith(flowName: string) {
    const view = renderEditor();
    await screen.findByTestId("editor");
    fireEvent.click(screen.getByRole("button", { name: "Open split editor" }));
    // The new right pane is active and waits for a workflow from the Explorer.
    expect(pane("Right")).toHaveTextContent("Select a workflow in the Explorer");
    expect(screen.getByText(/Opens in the/)).toHaveTextContent("Opens in the right pane");
    fireEvent.click(screen.getByRole("button", { name: `Explorer ${flowName}` }));
    await waitFor(() =>
      expect(within(pane("Right")).getByLabelText("Code")).toHaveValue(`# ${flowName}\n`),
    );
    return view;
  }

  it("opens a different workflow in each pane and saves the right pane's workflow", async () => {
    await openSplitWith("other_flow");

    expect(within(pane("Left")).getByLabelText("Code")).toHaveValue("from prefect import flow\n");
    expect(screen.getByRole("region", { name: "Left editor: first_calibration.py" })).toBeVisible();
    expect(screen.getByRole("region", { name: "Right editor: other_flow.py" })).toBeVisible();
    expect(screen.getByTestId("explorer")).toHaveAttribute("data-current", "other_flow");

    fireEvent.click(screen.getByTitle("Click to edit"));
    fireEvent.change(within(pane("Right")).getByLabelText("Code"), {
      target: { value: "# other_flow edited\n" },
    });
    // Only the right pane's workflow is modified.
    expect(within(pane("Right")).getByTitle("Unsaved changes")).toBeInTheDocument();
    expect(within(pane("Left")).queryByTitle("Unsaved changes")).not.toBeInTheDocument();

    await act(async () => {
      clickHeaderSave();
    });

    expect(saveFlow).toHaveBeenCalledTimes(1);
    expect(saveFlow).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "other_flow",
        code: "# other_flow edited\n",
        chip_id: "chip-b",
      }),
    );
    expect(within(pane("Left")).getByLabelText("Code")).toHaveValue("from prefect import flow\n");
  });

  it("saves and runs the workflow of the pane the user activated", async () => {
    mocks.executeFlow.mockResolvedValue({
      data: { execution_id: "20261113-001", flow_run_id: "run-1" },
    });
    await openSplitWith("other_flow");

    // Activate the left pane: actions and the Explorer now follow its workflow.
    fireEvent.click(within(pane("Left")).getByRole("button", { name: /first_calibration\.py/ }));
    expect(
      within(pane("Left")).getByRole("button", { name: /first_calibration\.py/ }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByTestId("explorer")).toHaveAttribute("data-current", "first_calibration");

    fireEvent.click(screen.getByTitle("Click to edit"));
    await act(async () => {
      clickHeaderSave();
    });
    expect(saveFlow).toHaveBeenCalledWith(
      expect.objectContaining({ name: "first_calibration", chip_id: "chip-a" }),
    );

    // Focusing the right editor makes it active, and Execute runs that workflow.
    fireEvent.focus(within(pane("Right")).getByLabelText("Code"));
    await confirmExecute();
    expect(mocks.executeFlow).toHaveBeenCalledTimes(1);
    expect(mocks.executeFlow).toHaveBeenCalledWith(
      "other_flow",
      expect.objectContaining({
        parameters: expect.objectContaining({ chip_id: "chip-b" }),
      }),
    );
  });

  it("asks before replacing or closing a right pane with unsaved changes", async () => {
    await openSplitWith("other_flow");
    fireEvent.click(screen.getByTitle("Click to edit"));
    fireEvent.change(within(pane("Right")).getByLabelText("Code"), {
      target: { value: "# draft\n" },
    });

    // Opening another workflow in the dirty pane waits for confirmation; Cancel keeps the draft.
    fireEvent.click(screen.getByRole("button", { name: "Explorer third_flow" }));
    const dialog = screen.getByRole("dialog", { name: "Discard unsaved changes?" });
    expect(dialog).toHaveTextContent("other_flow.py");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(within(pane("Right")).getByLabelText("Code")).toHaveValue("# draft\n");

    // Closing the split waits too.
    fireEvent.click(screen.getByRole("button", { name: "Close split editor" }));
    fireEvent.click(
      within(screen.getByRole("dialog", { name: "Discard unsaved changes?" })).getByRole("button", {
        name: "Cancel",
      }),
    );
    expect(within(pane("Right")).getByLabelText("Code")).toHaveValue("# draft\n");

    // Confirming replaces the right pane's workflow; the left pane is untouched.
    fireEvent.click(screen.getByRole("button", { name: "Explorer third_flow" }));
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));
    await waitFor(() =>
      expect(within(pane("Right")).getByLabelText("Code")).toHaveValue("# third_flow\n"),
    );
    expect(screen.getByRole("region", { name: "Right editor: third_flow.py" })).toBeVisible();
    expect(within(pane("Left")).getByLabelText("Code")).toHaveValue("from prefect import flow\n");
    expect(saveFlow).not.toHaveBeenCalled();
  });

  it("does not open one workflow in both panes", async () => {
    const { navigate } = await openSplitWith("other_flow");

    // Picking the left pane's workflow while the right pane is active focuses the left pane.
    fireEvent.click(screen.getByRole("button", { name: "Explorer first_calibration" }));

    expect(screen.getByRole("region", { name: "Right editor: other_flow.py" })).toBeVisible();
    expect(screen.getByTestId("explorer")).toHaveAttribute("data-current", "first_calibration");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("keeps the right pane's workflow when the left pane opens another", async () => {
    const { navigate } = await openSplitWith("other_flow");
    fireEvent.click(within(pane("Left")).getByRole("button", { name: /first_calibration\.py/ }));

    fireEvent.click(screen.getByRole("button", { name: "Explorer third_flow" }));

    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ href: "/workflow/third_flow?split=other_flow" }),
    );
  });

  it("asks before the single editor opens another workflow over unsaved changes", async () => {
    const { navigate } = renderEditor();
    await screen.findByTestId("editor");
    fireEvent.click(screen.getByTitle("Click to edit"));
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "# changed\n" } });

    fireEvent.click(screen.getByRole("button", { name: "Explorer other_flow" }));
    expect(navigate).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Discard changes" }));

    expect(navigate).toHaveBeenCalledWith(
      expect.objectContaining({ href: "/workflow/other_flow" }),
    );
  });

  it("keeps edits made while a save is pending and refreshes both workflow lists", async () => {
    const pending = deferred<Awaited<ReturnType<typeof saveFlow>>>();
    vi.mocked(saveFlow).mockReturnValue(pending.promise as ReturnType<typeof saveFlow>);
    const { client } = renderEditor();
    const invalidate = vi.spyOn(client, "invalidateQueries");
    await screen.findByTestId("editor");
    fireEvent.click(screen.getByTitle("Click to edit"));
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "# v1\n" } });

    await act(async () => {
      clickHeaderSave();
    });
    expect(saveFlow).toHaveBeenCalledWith(expect.objectContaining({ code: "# v1\n" }));

    // The user keeps typing while the save is in flight.
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "# v2\n" } });
    mocks.flowCode.first_calibration = "# v1\n";
    const loads = mocks.getFlow.mock.calls.length;
    await act(async () => {
      pending.resolve({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
      await pending.promise;
    });

    // The save refetches the workflow, which answers with the submitted source.
    await waitFor(() => expect(mocks.getFlow.mock.calls.length).toBeGreaterThan(loads));
    await waitFor(() =>
      expect(client.getQueryState(["flow", "first_calibration"])?.fetchStatus).toBe("idle"),
    );
    expect(screen.getByLabelText("Code")).toHaveValue("# v2\n");
    expect(screen.getByTitle("Unsaved changes")).toBeInTheDocument();
    // The submitted source is the new baseline: returning to it leaves nothing unsaved.
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "# v1\n" } });
    expect(screen.queryByTitle("Unsaved changes")).not.toBeInTheDocument();

    // The Workflow page's list and the editor's Explorer list are both refreshed.
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["flows"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/flows"] });
  });

  it("asks before deleting a workflow that failed to load over a right-pane draft", async () => {
    vi.mocked(deleteFlow).mockResolvedValue({} as Awaited<ReturnType<typeof deleteFlow>>);
    const { client, navigate } = renderEditor();
    await screen.findByTestId("editor");
    fireEvent.click(screen.getByRole("button", { name: "Open split editor" }));
    fireEvent.click(screen.getByRole("button", { name: "Explorer other_flow" }));
    await waitFor(() =>
      expect(within(pane("Right")).getByLabelText("Code")).toHaveValue("# other_flow\n"),
    );
    fireEvent.click(screen.getByTitle("Click to edit"));
    fireEvent.change(within(pane("Right")).getByLabelText("Code"), {
      target: { value: "# draft\n" },
    });

    // The left pane's source can no longer be loaded.
    mocks.failingFlows.add("first_calibration");
    await act(async () => {
      await client.invalidateQueries({ queryKey: ["flow", "first_calibration"] });
    });
    expect(await screen.findByText("Failed to load flow")).toBeInTheDocument();

    const deleteMetadata = async () => {
      fireEvent.click(screen.getByRole("button", { name: "Delete Flow Metadata" }));
      fireEvent.click(
        within(screen.getByRole("dialog", { name: "Delete Flow" })).getByRole("button", {
          name: "Delete",
        }),
      );
      return screen.findByRole("dialog", { name: "Discard unsaved changes?" });
    };

    // Cancel keeps the metadata and the right pane's draft.
    const dialog = await deleteMetadata();
    expect(dialog).toHaveTextContent("other_flow.py");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    await waitFor(() =>
      expect(
        screen.queryByRole("dialog", { name: "Discard unsaved changes?" }),
      ).not.toBeInTheDocument(),
    );
    expect(deleteFlow).not.toHaveBeenCalled();

    // Confirming discards the draft and deletes the left pane's workflow.
    const again = await deleteMetadata();
    await act(async () => {
      fireEvent.click(within(again).getByRole("button", { name: "Discard changes" }));
    });
    expect(deleteFlow).toHaveBeenCalledTimes(1);
    expect(deleteFlow).toHaveBeenCalledWith("first_calibration");
    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/workflow" })),
    );
  });
});

/** Presses Cmd/Ctrl+S in the Monaco editor. */
async function pressSaveShortcut() {
  const save = mocks.editorCommands.get(mocks.monaco.KeyMod.CtrlCmd | mocks.monaco.KeyCode.KeyS);
  if (!save) throw new Error("Cmd/Ctrl+S is not registered");
  await act(async () => {
    save();
    // Format and save settle over several promises; finish them inside act.
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

/** Unlocks the editor once the flow has loaded. */
async function unlockEditor() {
  await screen.findByTestId("editor");
  fireEvent.click(screen.getByTitle("Click to edit"));
}

/** Opens the Properties side panel from the activity bar button, which follows the header button. */
function openPropertiesPanel() {
  fireEvent.click(screen.getAllByRole("button", { name: "Properties" })[1]);
}

/** Clicks the header Save button, which precedes the mobile action button of the same name. */
function clickHeaderSave() {
  fireEvent.click(screen.getAllByRole("button", { name: "Save" })[0]);
}

/** Whether leaving the page now asks the browser to warn about unsaved changes. */
function warnsBeforeUnload() {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

describe("WorkflowEditorPageContent properties", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    mocks.editorCommands.clear();
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
  });

  it("saves the properties and the code through Cmd/Ctrl+S", async () => {
    vi.mocked(saveFlow).mockResolvedValue({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
    renderEditor();
    await unlockEditor();
    expect(warnsBeforeUnload()).toBe(false);

    openPropertiesPanel();
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: "  Daily T1  " },
    });
    fireEvent.change(screen.getByLabelText("Tags"), { target: { value: " t1, , daily " } });
    fireEvent.change(screen.getByLabelText("Default Interval (ns)"), {
      target: { value: " 150 * 1024 " },
    });
    expect(screen.queryByTitle("Unsaved changes")).toBeNull();
    expect(warnsBeforeUnload()).toBe(false);

    fireEvent.change(screen.getByLabelText("Code"), {
      target: { value: "from prefect import flow\n\n# edited\n" },
    });
    expect(screen.getByTitle("Unsaved changes")).toBeInTheDocument();
    expect(warnsBeforeUnload()).toBe(true);

    await pressSaveShortcut();

    await waitFor(() =>
      expect(mocks.toastSuccess).toHaveBeenCalledWith("first_calibration saved successfully!"),
    );
    expect(saveFlow).toHaveBeenCalledWith({
      name: "first_calibration",
      description: "Daily T1",
      code: "from prefect import flow\n\n# edited\n",
      flow_function_name: "first_calibration",
      chip_id: "chip-a",
      tags: ["t1", "daily"],
      folder: "",
      backend: "",
      default_parameters: { username: "alice", chip_id: "chip-a" },
      default_run_parameters: {
        interval: { value: "150 * 1024", value_type: "int", unit: "ns" },
      },
    });
    await waitFor(() => expect(screen.queryByTitle("Unsaved changes")).toBeNull());
    expect(warnsBeforeUnload()).toBe(false);
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it("saves the target backend chosen in the properties panel", async () => {
    vi.mocked(saveFlow).mockResolvedValue({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
    renderEditor();
    await unlockEditor();
    openPropertiesPanel();

    const backend = screen.getByLabelText("Backend");
    expect(backend).toHaveValue("");
    expect(screen.queryByTitle("Target backend")).toBeNull();
    // Configured and project-only backends without a task catalog are offered too.
    expect(
      within(backend)
        .getAllByRole("option")
        .map((option) => [option.getAttribute("value"), option.textContent]),
    ).toEqual([
      ["", "Default backend"],
      ["qubex", "Qubex (qubex)"],
      ["lab_rig", "lab_rig"],
      ["old_sim", "old_sim"],
    ]);
    fireEvent.change(backend, { target: { value: "lab_rig" } });
    expect(screen.getByTitle("Target backend")).toHaveTextContent("lab_rig");
    await expectNoA11yViolations();

    await pressSaveShortcut();

    await waitFor(() =>
      expect(saveFlow).toHaveBeenCalledWith(
        expect.objectContaining({ name: "first_calibration", backend: "lab_rig" }),
      ),
    );
  });

  it("keeps a saved backend the server no longer lists and resets it to the default", async () => {
    mocks.flowBackends.first_calibration = "retired_lab";
    vi.mocked(saveFlow).mockResolvedValue({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
    try {
      renderEditor();
      await unlockEditor();
      openPropertiesPanel();

      const backend = screen.getByLabelText("Backend");
      expect(backend).toHaveValue("retired_lab");
      expect(within(backend).getByRole("option", { name: "retired_lab" })).toBeInTheDocument();
      expect(screen.getByTitle("Target backend")).toHaveTextContent("retired_lab");
      await expectNoA11yViolations();

      fireEvent.change(backend, { target: { value: "" } });
      expect(screen.queryByTitle("Target backend")).toBeNull();
      await pressSaveShortcut();

      await waitFor(() =>
        expect(saveFlow).toHaveBeenCalledWith(expect.objectContaining({ backend: "" })),
      );
    } finally {
      delete mocks.flowBackends.first_calibration;
    }
  });

  it("edits the same target backend in the properties modal", async () => {
    mocks.flowBackends.first_calibration = "qubex";
    try {
      renderEditor();
      await unlockEditor();
      openPropertiesPanel();
      fireEvent.click(screen.getByRole("button", { name: "Advanced Settings" }));

      const dialog = await screen.findByRole("dialog");
      const backend = within(dialog).getByLabelText("Backend");
      expect(backend).toHaveValue("qubex");
      expect(backend).toHaveAccessibleDescription(/default backend when none is chosen/);
      fireEvent.change(backend, { target: { value: "old_sim" } });
      expect(screen.getByTitle("Target backend")).toHaveTextContent("old_sim");
      await expectNoA11yViolations();
    } finally {
      delete mocks.flowBackends.first_calibration;
    }
  });

  it("does not save through Cmd/Ctrl+S while the editor is locked", async () => {
    renderEditor();
    await screen.findByTitle("Click to edit");

    await pressSaveShortcut();

    expect(saveFlow).not.toHaveBeenCalled();
  });

  it("shows and focuses a hidden invalid username when saving by shortcut", async () => {
    renderEditor();
    await unlockEditor();
    openPropertiesPanel();
    fireEvent.change(screen.getByLabelText("Username *"), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Explorer" }));
    expect(screen.queryByLabelText("Username *")).toBeNull();

    await pressSaveShortcut();

    const username = await screen.findByLabelText("Username *");
    await waitFor(() => expect(document.activeElement).toBe(username));
    expect(username).toHaveAttribute("aria-invalid", "true");
    const error = document.getElementById(username.getAttribute("aria-describedby") ?? "");
    expect(error).toHaveTextContent("Please enter a username");
    expect(saveFlow).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();

    vi.mocked(saveFlow).mockResolvedValue({ data: {} } as Awaited<ReturnType<typeof saveFlow>>);
    fireEvent.change(username, { target: { value: " bob " } });
    await waitFor(() => expect(username).not.toHaveAttribute("aria-invalid", "true"));
    await pressSaveShortcut();
    await waitFor(() =>
      expect(saveFlow).toHaveBeenCalledWith(
        expect.objectContaining({
          default_parameters: { username: "bob", chip_id: "chip-a" },
        }),
      ),
    );
  });

  it("saves from the command palette and reports an invalid field in the open modal", async () => {
    renderEditor();
    await unlockEditor();
    fireEvent.click(screen.getAllByRole("button", { name: "Properties" })[0]);
    const dialog = await screen.findByRole("dialog", { name: "Properties" });
    fireEvent.change(within(dialog).getByLabelText("Username *"), { target: { value: "" } });

    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });
    fireEvent.click(await screen.findByRole("option", { name: /Save Flow/ }));

    const username = await within(
      await screen.findByRole("dialog", { name: "Properties" }),
    ).findByLabelText("Username *");
    await waitFor(() => expect(document.activeElement).toBe(username));
    expect(username).toHaveAttribute("aria-invalid", "true");
    expect(screen.getAllByText("Please enter a username").length).toBeGreaterThan(0);
    expect(saveFlow).not.toHaveBeenCalled();
  });

  it("keeps a failed save as a submission error", async () => {
    vi.mocked(saveFlow).mockRejectedValue(new Error("disk full"));
    renderEditor();
    await unlockEditor();

    clickHeaderSave();

    expect(
      await screen.findByText("Failed to save first_calibration: disk full"),
    ).toBeInTheDocument();
    expect(screen.queryByText("Please enter a username")).toBeNull();
  });

  it("shows the public message and error ID of an unexpected save failure", async () => {
    vi.mocked(saveFlow).mockRejectedValue(
      serverError({
        detail: "Failed to save the flow file",
        code: "flow_source_write_failed",
        error_id: "5c0ffee5c0ffee5c0ffee5c0ffee5c0f",
      }),
    );
    renderEditor();
    await unlockEditor();

    clickHeaderSave();

    expect(
      await screen.findByText(
        "Failed to save first_calibration: Failed to save the flow file (Error ID: 5c0ffee5c0ffee5c0ffee5c0ffee5c0f)",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/status code 500/)).toBeNull();
  });

  it("shows the public message and error ID when the flow cannot be read", async () => {
    mocks.getFlow.mockRejectedValueOnce(
      serverError({
        detail: "Failed to read the flow file",
        code: "flow_source_read_failed",
        error_id: "0123456789abcdef0123456789abcdef",
      }),
    );
    renderEditor();

    expect(await screen.findByText("Failed to load flow")).toBeInTheDocument();
    expect(
      screen.getByText("Failed to read the flow file (Error ID: 0123456789abcdef0123456789abcdef)"),
    ).toBeInTheDocument();
  });
});

describe("WorkflowEditorPageContent formatting", () => {
  const SAVED = "from prefect import flow\n";
  let fakeEditor: ReturnType<typeof createFakeEditor> | null = null;

  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    mocks.editorCommands.clear();
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
    const fake = createFakeMonaco();
    mocks.monacoLanguages = fake.monaco.languages;
    mocks.editorExtras = (onChange) => {
      fakeEditor = createFakeEditor(fake, SAVED, {
        onChange: (text) => act(() => onChange?.(text)),
      });
      return fakeEditor;
    };
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
    mocks.editorExtras = null;
    mocks.monacoLanguages = undefined;
    fakeEditor = null;
  });

  it("formats the draft before saving and saves the text the editor shows", async () => {
    const draft = "from prefect import flow\nx=1\n";
    const formatted = "from prefect import flow\n\nx = 1\n";
    mocks.formatSource.mockResolvedValue({ status: "formatted", source: formatted });
    vi.mocked(saveFlow).mockResolvedValue({
      data: { name: "first_calibration", file_path: "x.py", message: "ok", code: formatted },
    } as Awaited<ReturnType<typeof saveFlow>>);
    renderEditor();
    await unlockEditor();
    act(() => fakeEditor?.type(draft));

    await pressSaveShortcut();

    await waitFor(() =>
      expect(saveFlow).toHaveBeenCalledWith(expect.objectContaining({ code: formatted })),
    );
    expect(mocks.formatSource).toHaveBeenCalledWith({ source: draft });
    expect(screen.getByLabelText("Code")).toHaveValue(formatted);
    await waitFor(() => expect(screen.queryByTitle("Unsaved changes")).toBeNull());
  });

  it("saves a draft that cannot be parsed as written, so the save reports the error", async () => {
    const broken = "def broken(:\n";
    mocks.formatSource.mockResolvedValue({ status: "syntax_error", source: broken });
    vi.mocked(saveFlow).mockRejectedValue(new Error("Python syntax error in code"));
    renderEditor();
    await unlockEditor();
    act(() => fakeEditor?.type(broken));

    await pressSaveShortcut();

    await waitFor(() =>
      expect(saveFlow).toHaveBeenCalledWith(expect.objectContaining({ code: broken })),
    );
    expect(screen.getByLabelText("Code")).toHaveValue(broken);
  });

  it("does not save a draft edited while it was being formatted", async () => {
    const answer = deferredValue<{ status: "formatted"; source: string }>();
    mocks.formatSource.mockReturnValue(answer.promise);
    renderEditor();
    await unlockEditor();
    act(() => fakeEditor?.type(`${SAVED}x=1\n`));

    await pressSaveShortcut();
    act(() => fakeEditor?.type(`${SAVED}x=2\n`));
    await act(async () => {
      answer.resolve({ status: "formatted", source: `${SAVED}x = 1\n` });
    });

    expect(saveFlow).not.toHaveBeenCalled();
    expect(screen.getByLabelText("Code")).toHaveValue(`${SAVED}x=2\n`);
    expect(screen.getByTitle("Unsaved changes")).toBeInTheDocument();
    expect(mocks.toastWarning).toHaveBeenCalledWith(
      "Not saved: the workflow changed while it was being formatted",
      expect.anything(),
    );
  });

  it("disables Format Document in the command palette while the editor is locked", async () => {
    renderEditor();
    await screen.findByTestId("editor");

    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });

    expect(await screen.findByRole("option", { name: /Format Document/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });

  it("formats the draft from the command palette without saving it", async () => {
    mocks.formatSource.mockResolvedValue({ status: "formatted", source: `${SAVED}\n# f\n` });
    renderEditor();
    await unlockEditor();

    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });
    const option = await screen.findByRole("option", { name: /Format Document/ });
    await act(async () => {
      fireEvent.click(option);
    });

    await waitFor(() => expect(screen.getByLabelText("Code")).toHaveValue(`${SAVED}\n# f\n`));
    expect(mocks.formatSource).toHaveBeenCalledWith({ source: SAVED });
    expect(saveFlow).not.toHaveBeenCalled();
  });
});

describe("WorkflowEditorPageContent editor settings", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
    mocks.editorExtras = null;
  });

  it("applies zoom shortcuts to the editor and resets from the status bar", async () => {
    const updateOptions = vi.fn();
    mocks.editorExtras = () => ({ updateOptions });
    renderEditor();
    await screen.findByTestId("editor");

    fireEvent.keyDown(document.body, { key: "=", ctrlKey: true });

    await waitFor(() =>
      expect(updateOptions).toHaveBeenLastCalledWith({ fontSize: 16, wordWrap: "on" }),
    );
    const reset = screen.getByTitle("Reset Zoom (Ctrl+0)");
    expect(reset).toHaveTextContent("114%");

    fireEvent.click(reset);

    await waitFor(() =>
      expect(updateOptions).toHaveBeenLastCalledWith({ fontSize: 14, wordWrap: "on" }),
    );
    expect(screen.queryByTitle("Reset Zoom (Ctrl+0)")).toBeNull();
  });

  it("toggles the active editor's minimap from the command palette", async () => {
    const updateOptions = vi.fn();
    const getOption = vi.fn(() => ({ enabled: true }));
    mocks.editorExtras = () => ({ updateOptions, getOption });
    renderEditor();
    await screen.findByTestId("editor");

    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });
    fireEvent.click(await screen.findByRole("option", { name: /Toggle Minimap/ }));

    expect(getOption).toHaveBeenCalledWith(mocks.monaco.editor.EditorOption.minimap);
    expect(updateOptions).toHaveBeenLastCalledWith({ minimap: { enabled: false } });
  });
});

describe("WorkflowEditorPageContent archive", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.disabledReason = null;
    mocks.editorCommands.clear();
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
    mocks.archiveFlow.mockImplementation(async (flowName: string, body: { archived: boolean }) => {
      if (body.archived) mocks.archivedFlows.add(flowName);
      else mocks.archivedFlows.delete(flowName);
      return {
        data: {
          name: flowName,
          is_archived: body.archived,
          paused_schedules: body.archived ? 1 : 0,
          message: "ok",
        },
      };
    });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    mocks.archivedFlows.clear();
    window.localStorage.clear();
  });

  it("opens an archived workflow read-only with a banner that restores it", async () => {
    mocks.archivedFlows.add("first_calibration");
    renderEditor();
    const banner = await screen.findByText("This workflow is archived and read-only.");
    expect(screen.getByTestId("editor")).toHaveAttribute("readonly");
    expect(screen.getAllByText("Archived").length).toBeGreaterThan(0);
    // Edit and Save both say why they are unavailable.
    const readOnlyControls = screen.getAllByTitle(
      "This workflow is archived. Restore it to make changes.",
    );
    expect(readOnlyControls.map((control) => control.textContent)).toEqual(["Edit", "Save"]);
    for (const control of readOnlyControls) expect(control).toBeDisabled();
    expect(screen.getByTitle("This workflow is archived. Restore it to run it.")).toBeDisabled();
    expect(screen.getAllByRole("button", { name: "Save" })[0]).toBeDisabled();
    await expectNoA11yViolations();

    await pressSaveShortcut();
    expect(saveFlow).not.toHaveBeenCalled();

    const status = banner.closest("[role=status]");
    if (!(status instanceof HTMLElement)) throw new Error("banner not found");
    fireEvent.click(within(status).getByRole("button", { name: "Restore" }));
    await waitFor(() =>
      expect(mocks.archiveFlow).toHaveBeenCalledWith("first_calibration", { archived: false }),
    );
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Restored first_calibration", {
      description: undefined,
    });
    await waitFor(() =>
      expect(screen.queryByText("This workflow is archived and read-only.")).toBeNull(),
    );
    expect(screen.getByTestId("editor")).toHaveAttribute("readonly");
    expect(screen.getByTitle("Click to edit")).toBeEnabled();
  });

  it("archives the open workflow after confirming that its schedules pause", async () => {
    renderEditor();
    await screen.findByTestId("editor");

    fireEvent.click(screen.getByTitle("Archive this workflow"));
    const dialog = await screen.findByRole("dialog", { name: "Archive workflow" });
    expect(dialog).toHaveTextContent(
      /cron schedules are paused and scheduled one-time runs are cancelled automatically/,
    );
    await expectNoA11yViolations();
    fireEvent.click(within(dialog).getByRole("button", { name: "Archive" }));

    await waitFor(() =>
      expect(mocks.archiveFlow).toHaveBeenCalledWith("first_calibration", { archived: true }),
    );
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Archived first_calibration", {
      description: "Stopped 1 schedule",
    });
    await screen.findByText("This workflow is archived and read-only.");
    expect(screen.queryByRole("dialog", { name: "Archive workflow" })).toBeNull();
  });

  it("does not archive a workflow with unsaved changes", async () => {
    renderEditor();
    await unlockEditor();
    fireEvent.change(screen.getByLabelText("Code"), { target: { value: "# edited\n" } });

    expect(screen.getByTitle("Save or discard your changes before archiving.")).toBeDisabled();
  });

  it("does not archive a workflow with unsaved property edits", async () => {
    renderEditor();
    await screen.findByTestId("editor");
    openPropertiesPanel();
    fireEvent.change(screen.getByLabelText("Description"), { target: { value: "Edited" } });

    expect(screen.getByTitle("Save or discard your changes before archiving.")).toBeDisabled();
    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });
    expect(await screen.findByRole("option", { name: /Archive Flow/ })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });

  it("refuses a chat edit proposal while the workflow is being archived", async () => {
    const pending = deferred<{
      data: { name: string; is_archived: boolean; paused_schedules: number; message: string };
    }>();
    mocks.archiveFlow.mockReturnValue(pending.promise);
    renderEditor();
    const editor = await screen.findByTestId("editor");
    fireEvent.click(screen.getByTitle("Archive this workflow"));
    const dialog = await screen.findByRole("dialog", { name: "Archive workflow" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(mocks.archiveFlow).toHaveBeenCalled());

    let applied: void | boolean = undefined;
    act(() => {
      applied = mocks.chatPage?.applyCode?.("# from chat\n");
    });
    expect(applied).toBe(false);
    expect(editor).toHaveValue("from prefect import flow\n");

    mocks.archivedFlows.add("first_calibration");
    await act(async () => {
      pending.resolve({
        data: {
          name: "first_calibration",
          is_archived: true,
          paused_schedules: 0,
          message: "ok",
        },
      });
    });
    await screen.findByText("This workflow is archived and read-only.");
  });

  it("refuses a chat edit proposal for an archived workflow and accepts one after restore", async () => {
    mocks.archivedFlows.add("first_calibration");
    renderEditor();
    await screen.findByText("This workflow is archived and read-only.");
    const editor = screen.getByTestId("editor");

    let applied: void | boolean = undefined;
    act(() => {
      applied = mocks.chatPage?.applyCode?.("# from chat\n");
    });
    expect(applied).toBe(false);
    expect(editor).toHaveValue("from prefect import flow\n");
    expect(editor).toHaveAttribute("readonly");
    expect(screen.queryByTitle("Unsaved changes")).toBeNull();

    fireEvent.click(screen.getAllByRole("button", { name: "Restore" })[0]!);
    await waitFor(() =>
      expect(screen.queryByText("This workflow is archived and read-only.")).toBeNull(),
    );
    act(() => {
      applied = mocks.chatPage?.applyCode?.("# from chat\n");
    });
    expect(applied).toBe(true);
    expect(screen.getByTestId("editor")).toHaveValue("# from chat\n");
  });

  it("offers Archive and Restore in the command palette", async () => {
    renderEditor();
    await screen.findByTestId("editor");
    fireEvent.keyDown(document.body, { key: "P", ctrlKey: true, shiftKey: true });
    fireEvent.click(await screen.findByRole("option", { name: /Archive Flow/ }));
    expect(await screen.findByRole("dialog", { name: "Archive workflow" })).toBeInTheDocument();
  });
});

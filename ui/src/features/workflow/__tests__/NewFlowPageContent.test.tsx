import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { AxiosError, type AxiosResponse } from "axios";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  PROJECT_STORAGE_KEY,
  deferred,
  storeJourney,
  storedJourney,
} from "@/features/first-calibration/__tests__/journeyTestUtils";
import { NewFlowPageContent } from "@/features/workflow/NewFlowPageContent";
import {
  NEW_FLOW_SEARCH_DEFAULTS,
  newFlowSearchSchema,
} from "@/hooks/url-state/useNewFlowUrlState";
import { stringifySearch } from "@/lib/router/search";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderAtRoute } from "@/test/router";

const mocks = vi.hoisted(() => ({
  saveFlow: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
  projectId: "project-1",
  currentUsername: "alice",
  backends: [{ name: "qubex_emulator" }] as { name: string }[],
  defaultBackend: "qubex_emulator" as string | null,
  listFlowTemplates: vi.fn(),
  getFlowTemplate: vi.fn(),
  failTemplate: false,
  query: {
    chip_id: "chip-a",
    backend: "qubex_emulator",
    template: null,
    journey: "first-calibration",
  } as Record<string, string | null>,
}));

vi.mock("@/components/ui/MonacoEditor", () => ({
  MonacoEditor: function MockEditor({ value }: { value: string }) {
    return <pre data-testid="editor">{value}</pre>;
  },
}));

vi.mock("@/contexts/AuthContext", () => ({
  useAuth: () => ({ username: "alice" }),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: mocks.projectId, canEdit: true }),
}));

vi.mock("@/contexts/ChatDockContext", () => ({
  useChatDock: () => ({ registerPage: () => () => undefined, refreshPage: () => undefined }),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, error: mocks.toastError }),
}));

vi.mock("@/client/auth/auth", () => ({
  useGetCurrentUser: () => ({ data: { data: { username: mocks.currentUsername } } }),
}));

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: { data: { chips: [{ chip_id: "chip-a", size: 64 }] } },
  }),
}));

const EMULATOR_TEMPLATE_CODE = [
  "QUBEX_EMULATOR_CALIBRATION_TASKS: list[str] = [",
  '    "QubexEmulatorBringUp",',
  '    "CheckRabi",',
  "]",
  "MUX_IDS: list[int] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]",
  "",
].join("\n");

vi.mock("@/client/flow/flow", () => ({
  saveFlow: mocks.saveFlow,
  getFlowTemplate: (templateId: string) => {
    // A test may hold the response back by returning a promise from the spy.
    const gate: unknown = mocks.getFlowTemplate(templateId);
    if (mocks.failTemplate) return Promise.reject(new Error("template not found"));
    return Promise.resolve(gate).then(() => ({
      data: {
        id: "qubex_emulator_calibration",
        name: "Qubex Emulator Calibration",
        description: "",
        category: "testing",
        backend: "qubex_emulator",
        filename: "qubex_emulator.py",
        code: EMULATOR_TEMPLATE_CODE,
        function_name: "qubex_emulator_calibration",
      },
    }));
  },
  listFlowTemplates: (params: { backend?: string }) => {
    mocks.listFlowTemplates(params);
    return Promise.resolve({
      data: [
        {
          id: "qubex_emulator_calibration",
          name: "Qubex Emulator Calibration",
          description: "",
          category: "testing",
          backend: "qubex_emulator",
          filename: "qubex_emulator.py",
          function_name: "qubex_emulator_calibration",
        },
      ],
    });
  },
  useListFlows: () => ({ data: { data: { flows: [] } } }),
}));

vi.mock("@/client/task-file/task-file", () => ({
  getTaskFileSettings: () => Promise.resolve({ data: { default_backend: mocks.defaultBackend } }),
  listTaskFileBackends: () => Promise.resolve({ data: { backends: mocks.backends } }),
}));

/** Renders the page at a URL holding `mocks.query`; `seed` may warm the query cache first. */
async function renderPage(seed?: (client: QueryClient) => void) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  seed?.(client);
  const page = () => (
    <QueryClientProvider client={client}>
      <NewFlowPageContent />
    </QueryClientProvider>
  );
  const view = await renderAtRoute(page(), {
    url: `/workflow/new${stringifySearch(mocks.query)}`,
    path: "/workflow/new",
    validateSearch: newFlowSearchSchema,
    searchDefaults: NEW_FLOW_SEARCH_DEFAULTS,
  });
  return {
    navigate: view.navigate,
    urlUpdates: view.urlUpdates,
    rerender: () => view.rerender(page()),
  };
}

function nameInput() {
  return screen.getByLabelText("Flow Name *") as HTMLInputElement;
}

/** Waits for the suggested flow name, then clicks Save Flow. */
async function save() {
  await waitFor(() => expect(nameInput().value).toBe("first_calibration"));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /Save Flow/ }));
  });
}

function conflict(name: string) {
  return new AxiosError("Request failed with status code 409", "ERR_BAD_REQUEST", undefined, null, {
    status: 409,
    statusText: "Conflict",
    headers: {},
    config: {},
    data: { detail: `Flow '${name}' already exists. Choose another name.` },
  } as AxiosResponse);
}

describe("NewFlowPageContent", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
    storeJourney("project-1", { chipId: "chip-a" });
    storeJourney("project-2", { chipId: "chip-a" });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
    mocks.currentUsername = "alice";
  });

  it("creates the flow without overwriting and reports it to the guide", async () => {
    mocks.saveFlow.mockResolvedValue({ data: { name: "first_calibration" } });
    const { navigate } = await renderPage();

    await save();

    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({ href: "/workflow/first_calibration" }),
      ),
    );
    expect(mocks.saveFlow).toHaveBeenCalledWith(
      expect.objectContaining({
        name: "first_calibration",
        chip_id: "chip-a",
        create_only: true,
        // The selected template backend becomes the flow's target backend.
        backend: "qubex_emulator",
      }),
    );
    expect(storedJourney("project-1").flowName).toBe("first_calibration");
  });

  it("summarizes the tasks and MUX targets of the code for the guide, read only", async () => {
    await renderPage();

    const summary = await screen.findByRole("region", {
      name: "What this flow runs",
    });
    expect(summary).toHaveAttribute("data-coachmark-ready", "true");
    expect(summary).toHaveTextContent("1. QubexEmulatorBringUp");
    expect(summary).toHaveTextContent("2. CheckRabi");
    expect(summary).toHaveTextContent("MUX 0–15 of chip-a");
    // The editor keeps the template's code; the guide never rewrites or saves it.
    expect((await screen.findByTestId("editor")).textContent).toBe(EMULATOR_TEMPLATE_CODE);
    expect(mocks.saveFlow).not.toHaveBeenCalled();
  });

  it("keeps every typed chip ID keystroke and replaces the URL's entry with it", async () => {
    const { urlUpdates } = await renderPage();
    const chip = screen.getByPlaceholderText("64Qv3") as HTMLInputElement;
    expect(chip.value).toBe("chip-a");

    // The second keystroke lands before the router has applied the first.
    fireEvent.change(chip, { target: { value: "c" } });
    fireEvent.change(chip, { target: { value: "ch" } });
    expect(chip.value).toBe("ch");
    await waitFor(() =>
      expect(urlUpdates[urlUpdates.length - 1]).toEqual({
        searchStr: "?chip_id=ch&backend=qubex_emulator&journey=first-calibration",
        history: "replace",
      }),
    );
    expect(chip.value).toBe("ch");
  });

  it("shows no guide summary in the ordinary editor", async () => {
    mocks.query.journey = null;
    try {
      await renderPage();
      await waitFor(() =>
        expect(screen.getByTestId("editor").textContent).toBe(EMULATOR_TEMPLATE_CODE),
      );
      expect(screen.queryByRole("region", { name: "What this flow runs" })).toBeNull();
    } finally {
      mocks.query.journey = "first-calibration";
    }
  });

  it("keeps the inputs and asks for another name when the name is taken", async () => {
    mocks.saveFlow.mockRejectedValue(conflict("first_calibration"));
    const { navigate } = await renderPage();
    // The template sets the description when it loads; type after that.
    await waitFor(() =>
      expect(screen.getByTestId("editor").textContent).toBe(EMULATOR_TEMPLATE_CODE),
    );
    fireEvent.change(screen.getByPlaceholderText("Describe your flow..."), {
      target: { value: "My first run" },
    });

    await save();

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("A flow named first_calibration already exists");
    expect(nameInput().value).toBe("first_calibration");
    expect(nameInput()).toHaveAttribute("aria-invalid", "true");
    expect(nameInput().getAttribute("aria-describedby")).toBe(alert.id);
    expect(document.activeElement).toBe(nameInput());
    expect(
      (screen.getByPlaceholderText("Describe your flow...") as HTMLTextAreaElement).value,
    ).toBe("My first run");
    expect(navigate).not.toHaveBeenCalled();
    expect(storedJourney("project-1").flowName).toBeNull();

    // Editing the name clears the conflict so the next save starts clean.
    fireEvent.change(nameInput(), { target: { value: "first_calibration_2" } });
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("ignores a save that answers after the user switched project", async () => {
    const pending = deferred<{ data: { name: string } }>();
    mocks.saveFlow.mockReturnValue(pending.promise);
    const view = await renderPage();

    await save();
    expect(mocks.saveFlow).toHaveBeenCalledTimes(1);

    mocks.projectId = "project-2";
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-2");
    view.rerender();
    await act(async () => {
      pending.resolve({ data: { name: "first_calibration" } });
      await pending.promise;
    });

    expect(view.navigate).not.toHaveBeenCalled();
    expect(mocks.toastSuccess).not.toHaveBeenCalled();
    expect(storedJourney("project-1").flowName).toBeNull();
    expect(storedJourney("project-2").flowName).toBeNull();
  });

  it("ignores a failed save that answers after the user switched project", async () => {
    const pending = deferred<never>();
    mocks.saveFlow.mockReturnValue(pending.promise);
    const view = await renderPage();

    await save();
    mocks.projectId = "project-2";
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-2");
    view.rerender();
    await act(async () => {
      pending.reject(conflict("first_calibration"));
      await pending.promise.catch(() => undefined);
    });

    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("NewFlowPageContent metadata form", () => {
  beforeEach(() => {
    mocks.projectId = "project-1";
    mocks.query.journey = null;
    window.localStorage.setItem(PROJECT_STORAGE_KEY, "project-1");
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    window.localStorage.clear();
    mocks.query.journey = "first-calibration";
    mocks.currentUsername = "alice";
  });

  /** Waits for the default template, which fills the description and the entrypoint. */
  async function waitForTemplate() {
    await waitFor(() =>
      expect(screen.getByTestId("editor").textContent).toBe(EMULATOR_TEMPLATE_CODE),
    );
  }

  /** Clicks Save Flow and lets the form validate. */
  async function clickSave() {
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Save Flow/ }));
    });
  }

  it("shows a missing or malformed flow name next to the field instead of saving", async () => {
    await renderPage();
    await waitForTemplate();

    await clickSave();

    expect(nameInput()).toHaveAttribute("aria-invalid", "true");
    const error = document.getElementById(nameInput().getAttribute("aria-describedby") ?? "");
    expect(error).toHaveTextContent("Please enter a flow name");

    fireEvent.change(nameInput(), { target: { value: "my-flow" } });
    await waitFor(() =>
      expect(
        document.getElementById(nameInput().getAttribute("aria-describedby") ?? ""),
      ).toHaveTextContent("Flow name must contain only alphanumeric characters and underscores"),
    );

    expect(mocks.saveFlow).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("opens the hidden properties panel and focuses the invalid name on Save", async () => {
    await renderPage();
    await waitForTemplate();
    const toggle = screen.getAllByRole("button", { name: "Hide properties" })[0];
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await clickSave();

    await waitFor(() => expect(document.activeElement).toBe(nameInput()));
    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(nameInput()).toHaveAttribute("aria-invalid", "true");
    expect(
      document.getElementById(nameInput().getAttribute("aria-describedby") ?? ""),
    ).toHaveTextContent("Please enter a flow name");
    expect(mocks.saveFlow).not.toHaveBeenCalled();
  });

  it("shows a missing username next to the field instead of saving", async () => {
    mocks.currentUsername = "";
    await renderPage();
    await waitForTemplate();
    fireEvent.change(nameInput(), { target: { value: "daily_t1" } });

    await clickSave();

    const username = screen.getByLabelText("Username *");
    expect(username).toHaveAttribute("aria-invalid", "true");
    expect(
      document.getElementById(username.getAttribute("aria-describedby") ?? ""),
    ).toHaveTextContent("Please enter a username");
    expect(nameInput()).not.toHaveAttribute("aria-invalid");
    expect(mocks.saveFlow).not.toHaveBeenCalled();
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it("submits the trimmed metadata and the normalized tags", async () => {
    mocks.saveFlow.mockResolvedValue({ data: { name: "daily_t1" } });
    const { navigate } = await renderPage();
    await waitForTemplate();
    fireEvent.change(nameInput(), { target: { value: "  daily_t1 " } });
    fireEvent.change(screen.getByPlaceholderText("Describe your flow..."), {
      target: { value: " Daily T1 check " },
    });
    fireEvent.change(screen.getByLabelText("Username *"), { target: { value: " bob " } });
    fireEvent.change(screen.getByPlaceholderText("tag1, tag2, tag3"), {
      target: { value: " t1, ,daily ,  " },
    });
    fireEvent.change(screen.getByPlaceholderText("daily/t1"), { target: { value: " daily/t1 " } });

    await clickSave();

    await waitFor(() =>
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({ href: "/workflow/daily_t1" }),
      ),
    );
    expect(mocks.saveFlow).toHaveBeenCalledWith({
      create_only: true,
      name: "daily_t1",
      description: "Daily T1 check",
      code: EMULATOR_TEMPLATE_CODE,
      flow_function_name: "qubex_emulator_calibration",
      chip_id: "chip-a",
      tags: ["t1", "daily"],
      folder: "daily/t1",
      backend: "qubex_emulator",
      default_parameters: { username: "bob", chip_id: "chip-a" },
    });
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  // A CALIB_TASKS_PATH directory without backend directories lists no backends, while the
  // plugins still serve the configured default backend's templates.
  describe("when the task directory lists no backends", () => {
    beforeEach(() => {
      mocks.backends = [];
      mocks.query.backend = null;
    });

    afterEach(() => {
      mocks.backends = [{ name: "qubex_emulator" }];
      mocks.defaultBackend = "qubex_emulator";
      mocks.query.backend = "qubex_emulator";
    });

    it("falls back to the configured default backend and loads its template", async () => {
      const { urlUpdates } = await renderPage();
      await waitForTemplate();

      const backend = screen.getByLabelText("Backend") as HTMLSelectElement;
      expect(backend.value).toBe("qubex_emulator");
      expect(backend).toBeEnabled();
      expect(mocks.listFlowTemplates).toHaveBeenCalledWith({ backend: "qubex_emulator" });
      expect(urlUpdates[urlUpdates.length - 1]?.searchStr).toContain("backend=qubex_emulator");
      await expectNoA11yViolations();
    });

    it("selects nothing when the default backend is blank", async () => {
      mocks.defaultBackend = "   ";
      await renderPage();

      const backend = screen.getByLabelText("Backend") as HTMLSelectElement;
      await waitFor(() => expect(backend).toBeDisabled());
      expect(backend.value).toBe("");
      expect(mocks.listFlowTemplates).not.toHaveBeenCalled();
    });
  });

  // A link may name a plugin template without its backend; the flow must still target the
  // plugin backend's work pool rather than the configured default's.
  describe("when the URL names a template but no backend", () => {
    beforeEach(() => {
      mocks.backends = [{ name: "qubex" }, { name: "qubex_emulator" }];
      mocks.defaultBackend = "qubex";
      mocks.query.backend = null;
      mocks.query.template = "qubex_emulator_calibration";
    });

    afterEach(() => {
      mocks.backends = [{ name: "qubex_emulator" }];
      mocks.defaultBackend = "qubex_emulator";
      mocks.failTemplate = false;
      mocks.query.backend = "qubex_emulator";
      mocks.query.template = null;
    });

    it("starts on the template's backend and saves the flow for it", async () => {
      mocks.saveFlow.mockResolvedValue({ data: { name: "emulator_daily" } });
      const { urlUpdates } = await renderPage();
      await waitForTemplate();

      const backend = screen.getByLabelText("Backend") as HTMLSelectElement;
      expect(backend.value).toBe("qubex_emulator");
      expect(mocks.getFlowTemplate).toHaveBeenCalledWith("qubex_emulator_calibration");
      expect(mocks.listFlowTemplates).toHaveBeenCalledWith({ backend: "qubex_emulator" });
      expect(mocks.listFlowTemplates).not.toHaveBeenCalledWith({ backend: "qubex" });
      expect(urlUpdates[urlUpdates.length - 1]?.searchStr).toContain("backend=qubex_emulator");

      fireEvent.change(nameInput(), { target: { value: "emulator_daily" } });
      await clickSave();

      await waitFor(() =>
        expect(mocks.saveFlow).toHaveBeenCalledWith(
          expect.objectContaining({ name: "emulator_daily", backend: "qubex_emulator" }),
        ),
      );
    });

    it("waits for the template lookup even when the settings are already cached", async () => {
      const lookup = deferred<void>();
      mocks.getFlowTemplate.mockImplementationOnce(() => lookup.promise);
      const { urlUpdates } = await renderPage((client) => {
        client.setQueryData(["taskFileSettings"], { default_backend: "qubex" });
        client.setQueryData(["taskFileBackends"], {
          backends: [{ name: "qubex" }, { name: "qubex_emulator" }],
        });
      });

      // The settings are cached, yet no backend is chosen while the lookup is in flight.
      await waitFor(() =>
        expect(mocks.getFlowTemplate).toHaveBeenCalledWith("qubex_emulator_calibration"),
      );
      expect(urlUpdates.some((update) => update.searchStr.includes("backend="))).toBe(false);
      expect(mocks.listFlowTemplates).not.toHaveBeenCalled();

      await act(async () => lookup.resolve());
      await waitForTemplate();

      expect((screen.getByLabelText("Backend") as HTMLSelectElement).value).toBe("qubex_emulator");
      expect(urlUpdates[urlUpdates.length - 1]?.searchStr).toContain("backend=qubex_emulator");
      expect(mocks.listFlowTemplates).toHaveBeenCalledWith({ backend: "qubex_emulator" });
      expect(mocks.listFlowTemplates).not.toHaveBeenCalledWith({ backend: "qubex" });
    });

    it("falls back to the configured default backend when the template cannot be read", async () => {
      mocks.failTemplate = true;
      await renderPage();

      await waitFor(() =>
        expect(mocks.listFlowTemplates).toHaveBeenCalledWith({ backend: "qubex" }),
      );
      expect((screen.getByLabelText("Backend") as HTMLSelectElement).value).toBe("qubex");
    });
  });

  it("keeps a URL backend the task directory does not list", async () => {
    mocks.query.backend = "qubex";
    try {
      await renderPage();

      const backend = screen.getByLabelText("Backend") as HTMLSelectElement;
      await waitFor(() =>
        expect(mocks.listFlowTemplates).toHaveBeenCalledWith({ backend: "qubex" }),
      );
      expect(backend.value).toBe("qubex");
      expect(Array.from(backend.options, (option) => option.value)).toEqual(
        expect.arrayContaining(["qubex", "qubex_emulator"]),
      );
    } finally {
      mocks.query.backend = "qubex_emulator";
    }
  });

  it("leaves an empty entrypoint out of the request", async () => {
    mocks.saveFlow.mockResolvedValue({ data: { name: "daily_t1" } });
    await renderPage();
    await waitForTemplate();
    fireEvent.change(nameInput(), { target: { value: "daily_t1" } });
    fireEvent.change(screen.getByPlaceholderText("simple_flow"), { target: { value: "  " } });

    await clickSave();

    await waitFor(() => expect(mocks.saveFlow).toHaveBeenCalledTimes(1));
    expect(mocks.saveFlow.mock.calls[0][0].flow_function_name).toBeUndefined();
    expect(mocks.saveFlow.mock.calls[0][0].tags).toEqual([]);
  });
});

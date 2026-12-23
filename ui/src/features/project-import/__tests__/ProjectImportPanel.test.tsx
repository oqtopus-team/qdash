import { QueryClient, QueryClientProvider, useMutation } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectImportPanel } from "@/features/project-import/ProjectImportPanel";
import type {
  ProjectImportApplyRequest,
  ProjectImportPreviewResponse,
  ProjectImportRecordResponse,
  ProjectImportRequest,
} from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  projectId: "dst",
  canEdit: true,
  preview: vi.fn(),
  apply: vi.fn(),
  chipsProject: [] as string[],
  toastSuccess: vi.fn(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    projectId: mocks.projectId,
    canEdit: mocks.canEdit,
    projects: [
      { project_id: "dst", name: "Destination" },
      { project_id: "src", name: "Source lab" },
      { project_id: "other", name: "Other lab" },
    ],
  }),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, error: vi.fn() }),
}));

vi.mock("@/client/chip/chip", () => ({
  getListChipsQueryKey: () => ["/chips"],
  useListChips: (options: { request?: { headers?: Record<string, string> } }) => {
    mocks.chipsProject.push(options.request?.headers?.["X-Project-Id"] ?? "");
    return { data: { data: { chips: [{ chip_id: "chipA" }] } }, isLoading: false };
  },
}));

vi.mock("@/client/projects/projects", () => ({
  getListProjectImportsQueryKey: (projectId: string) => ["imports", projectId],
  useListProjectImports: () => ({
    data: {
      data: {
        imports: [
          {
            import_id: "imp-1",
            source_project_id: "src",
            source_chip_id: "chipA",
            target_chip_id: "chipA",
            actor: "alice",
            imported_at: "2026-12-20T01:00:00Z",
            counts: { applied_count: 3, skipped_count: 1 },
          },
          {
            import_id: "imp-0",
            source_project_id: "other",
            source_chip_id: "chipB",
            target_chip_id: "chipB",
            actor: "alice",
            imported_at: "2026-12-19T01:00:00Z",
            counts: { applied_count: 2, skipped_count: 0 },
            status: "running",
          },
        ],
      },
    },
    isLoading: false,
    isError: false,
  }),
  usePreviewProjectImport: () =>
    useMutation({
      mutationFn: (variables: { projectId: string; data: ProjectImportRequest }) =>
        mocks.preview(variables),
    }),
  useApplyProjectImport: () =>
    useMutation({
      mutationFn: (variables: { projectId: string; data: ProjectImportApplyRequest }) =>
        mocks.apply(variables),
    }),
}));

const previewResponse: ProjectImportPreviewResponse = {
  destination_project_id: "dst",
  source_project_id: "src",
  source_chip_id: "chipA",
  target_chip_id: "chipA",
  target_chip_exists: true,
  conflict_policy: "skip",
  counts: { import_count: 1, unchanged_count: 1, conflict_count: 1, missing_count: 0 },
  repair_count: 0,
  preview_token: "token-1",
  items: [
    {
      target_type: "qubit",
      qid: "0",
      parameter_name: "qubit_frequency",
      action: "import",
      source_value: 5.0,
      source_unit: "GHz",
    },
    {
      target_type: "qubit",
      qid: "0",
      parameter_name: "t1",
      action: "conflict",
      source_value: 40,
      destination_value: 35,
      source_unit: "us",
      destination_unit: "us",
    },
    {
      target_type: "coupling",
      qid: "0-1",
      parameter_name: "zx90_gate_fidelity",
      action: "unchanged",
      source_value: 0.99,
      destination_value: 0.99,
    },
  ],
};

const applyResponse: Partial<ProjectImportRecordResponse> = {
  import_id: "imp-2",
  source_chip_id: "chipA",
  target_chip_id: "chipA",
  counts: { applied_count: 1, skipped_count: 1 },
};

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const ui = () => (
    <QueryClientProvider client={client}>
      <ProjectImportPanel />
    </QueryClientProvider>
  );
  const view = render(ui());
  return { ...view, rerender: () => view.rerender(ui()) };
}

function selectSource() {
  fireEvent.change(screen.getByLabelText("Source project"), { target: { value: "src" } });
  fireEvent.change(screen.getByLabelText("Source chip"), { target: { value: "chipA" } });
}

describe("ProjectImportPanel", () => {
  beforeEach(() => {
    mocks.projectId = "dst";
    mocks.canEdit = true;
    mocks.chipsProject = [];
    mocks.preview.mockResolvedValue({ data: previewResponse });
    mocks.apply.mockResolvedValue({ data: applyResponse });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("requires a source project and chip before previewing", async () => {
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    expect(await screen.findByText("Choose a source project.")).toBeInTheDocument();
    expect(screen.getByText("Choose a source chip.")).toBeInTheDocument();
    expect(mocks.preview).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("lists chips of the source project, not the current one", () => {
    renderPanel();

    selectSource();

    expect(mocks.chipsProject).toContain("src");
    expect(screen.getByRole("option", { name: "chipA" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Destination" })).not.toBeInTheDocument();
  });

  it("previews the selection and imports exactly what was previewed", async () => {
    renderPanel();
    selectSource();
    fireEvent.change(screen.getByLabelText("Qubit IDs"), { target: { value: "0, 1 0" } });

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const preview = await screen.findByRole("region", { name: /Preview: chipA into chipA/ });
    const expectedRequest: ProjectImportRequest = {
      source_project_id: "src",
      source_chip_id: "chipA",
      target_chip_id: null,
      include_chip_metadata: true,
      include_parameters: true,
      qids: ["0", "1"],
      coupling_ids: [],
      parameter_names: [],
      conflict_policy: "skip",
    };
    expect(mocks.preview).toHaveBeenCalledWith({ projectId: "dst", data: expectedRequest });
    expect(within(preview).getByText("5 GHz")).toBeInTheDocument();
    expect(within(preview).getByRole("note")).toHaveTextContent("1 destination value(s)");
    await expectNoA11yViolations();

    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item(s)" }));

    await waitFor(() =>
      expect(mocks.apply).toHaveBeenCalledWith({
        projectId: "dst",
        data: { ...expectedRequest, preview_token: "token-1" },
      }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Imported 1 item(s) from chipA into chipA; kept 1 conflicting destination value(s).",
    );
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Imported 1 item(s)");
  });

  it("blocks the import after the selection changes until previewed again", async () => {
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    fireEvent.change(screen.getByLabelText("When the destination differs"), {
      target: { value: "overwrite" },
    });

    expect(
      await within(preview).findByText("The selection changed. Preview again before importing."),
    ).toBeInTheDocument();
    expect(within(preview).getByRole("button", { name: "Import 1 item(s)" })).toBeDisabled();
  });

  it("filters preview rows by action", async () => {
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    fireEvent.click(within(preview).getByRole("button", { name: "Conflict 1" }));

    expect(within(preview).getByText("t1")).toBeInTheDocument();
    expect(within(preview).queryByText("qubit_frequency")).not.toBeInTheDocument();
  });

  it("drops a preview when the active project changes, so it never imports elsewhere", async () => {
    const view = renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("region", { name: /Preview/ });

    mocks.projectId = "other";
    view.rerender();

    expect(screen.queryByRole("region", { name: /Preview/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Source project")).toHaveValue("");
    expect(mocks.apply).not.toHaveBeenCalled();
  });

  it("hides the preview and its import action when edit permission is lost", async () => {
    const view = renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    await screen.findByRole("region", { name: /Preview/ });

    mocks.canEdit = false;
    view.rerender();

    expect(screen.queryByRole("region", { name: /Preview/ })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
    expect(mocks.apply).not.toHaveBeenCalled();
  });

  it("explains an over-long selection list next to its field", async () => {
    renderPanel();
    selectSource();
    const qids = screen.getByLabelText("Qubit IDs");
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");
    fireEvent.change(qids, { target: { value: tooMany } });

    fireEvent.click(screen.getByRole("button", { name: "Preview" }));

    const error = await screen.findByText("Select at most 2048 entries.");
    expect(qids).toHaveAttribute("aria-invalid", "true");
    expect(qids.getAttribute("aria-describedby")).toContain(error.id);
    expect(mocks.preview).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("refreshes the history and chips when an import fails", async () => {
    const invalidate = vi.spyOn(QueryClient.prototype, "invalidateQueries");
    mocks.apply.mockRejectedValue(new Error("storage down"));
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item(s)" }));

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["imports", "dst"] }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/chips"] });
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    // The failed import may have written values, so its preview no longer describes them.
    expect(screen.queryByRole("region", { name: /Preview/ })).not.toBeInTheDocument();
    invalidate.mockRestore();
  });

  it("has nothing to run when every selected value is unchanged and complete", async () => {
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        counts: { import_count: 0, unchanged_count: 1, conflict_count: 0, missing_count: 0 },
        items: [previewResponse.items[2]],
      },
    });
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    expect(within(preview).getByRole("button", { name: "Nothing to import" })).toBeDisabled();
  });

  it("never counts a value in an incompatible unit as written, and explains it", async () => {
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        conflict_policy: "overwrite",
        counts: { import_count: 0, unchanged_count: 0, conflict_count: 2, missing_count: 0 },
        items: [
          { ...previewResponse.items[1] },
          {
            target_type: "qubit",
            qid: "1",
            parameter_name: "qubit_frequency",
            action: "conflict",
            source_value: 5.1,
            destination_value: 3,
            source_unit: "GHz",
            destination_unit: "us",
            blocked: true,
            reason: "Source unit 'GHz' cannot replace destination unit 'us'",
          },
          {
            target_type: "qubit",
            qid: "2",
            parameter_name: "t1",
            action: "import",
            source_value: "NaN",
            problem: "Parameter measurement must be finite",
          },
        ],
      },
    });
    renderPanel();
    selectSource();
    fireEvent.change(screen.getByLabelText("When the destination differs"), {
      target: { value: "overwrite" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    expect(within(preview).getByRole("button", { name: "Import 2 item(s)" })).toBeEnabled();
    expect(within(preview).getByRole("note")).toHaveTextContent(
      "1 destination value(s) differ from the source and will be overwritten. 1 value(s) in an incompatible unit are always kept.",
    );
    expect(
      within(preview).getByText("Source unit 'GHz' cannot replace destination unit 'us'"),
    ).toBeInTheDocument();
    expect(within(preview).getByText("Parameter measurement must be finite")).toBeInTheDocument();
    expect(within(preview).getByRole("alert")).toHaveTextContent(
      "1 source value(s) cannot be imported",
    );
    await expectNoA11yViolations();
  });

  it("lets an unchanged selection run again to finish an earlier failed import", async () => {
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        counts: { import_count: 0, unchanged_count: 1, conflict_count: 0, missing_count: 0 },
        repair_count: 1,
        items: [previewResponse.items[2]],
      },
    });
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    const rerun = within(preview).getByRole("button", { name: "Run import again" });
    expect(rerun).toBeEnabled();
    fireEvent.click(rerun);

    await waitFor(() => expect(mocks.apply).toHaveBeenCalled());
  });

  it("has nothing to run when every selected item is missing", async () => {
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        counts: { import_count: 0, unchanged_count: 0, conflict_count: 0, missing_count: 1 },
        items: [{ target_type: "qubit", qid: "99", parameter_name: "", action: "missing" }],
      },
    });
    renderPanel();
    selectSource();
    fireEvent.click(screen.getByRole("button", { name: "Preview" }));
    const preview = await screen.findByRole("region", { name: /Preview/ });

    expect(within(preview).getByRole("button", { name: "Nothing to import" })).toBeDisabled();
  });

  it("shows the import history but no form to viewers", async () => {
    mocks.canEdit = false;
    renderPanel();

    expect(
      screen.getByText("Editors and owners of this project can import from other projects."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    const history = screen.getByRole("region", { name: "Recent imports" });
    expect(within(history).getByText(/Source lab/)).toBeInTheDocument();
    // An import interrupted before its final record still shows as running.
    expect(within(history).getByText("Running")).toBeInTheDocument();
    await expectNoA11yViolations();
  });
});

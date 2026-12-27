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
  projects: [] as { project_id: string; name: string }[],
  chips: {} as Record<string, string[]>,
  imports: [] as Partial<ProjectImportRecordResponse>[],
  toastSuccess: vi.fn(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    projectId: mocks.projectId,
    canEdit: mocks.canEdit,
    projects: mocks.projects,
  }),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, error: vi.fn() }),
}));

vi.mock("@/client/chip/chip", () => ({
  getListChipsQueryKey: () => ["/chips"],
  useListChips: (options: { request?: { headers?: Record<string, string> } }) => {
    const sourceProjectId = options.request?.headers?.["X-Project-Id"] ?? "";
    mocks.chipsProject.push(sourceProjectId);
    const chips = (mocks.chips[sourceProjectId] ?? []).map((chip_id) => ({ chip_id }));
    return { data: { data: { chips } }, isLoading: false, isError: false };
  },
}));

vi.mock("@/client/projects/projects", () => ({
  getListProjectImportsQueryKey: (projectId: string) => ["imports", projectId],
  useListProjectImports: () => ({
    data: {
      data: {
        imports: mocks.imports,
      },
    },
    isLoading: false,
    isError: false,
  }),
  usePreviewProjectArchiveImport: () => useMutation({ mutationFn: vi.fn() }),
  useRepreviewProjectArchiveImport: () => useMutation({ mutationFn: vi.fn() }),
  useApplyProjectArchiveImport: () => useMutation({ mutationFn: vi.fn() }),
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

const importRecords: Partial<ProjectImportRecordResponse>[] = [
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
];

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

function openAdvanced() {
  fireEvent.click(screen.getByRole("button", { name: "Advanced options" }));
}

async function previewImport() {
  fireEvent.click(screen.getByRole("button", { name: "Preview import" }));
  return screen.findByRole("region", { name: "Import preview" });
}

function openDetails(preview: HTMLElement) {
  fireEvent.click(within(preview).getByRole("button", { name: "View detailed changes" }));
}

describe("ProjectImportPanel", () => {
  beforeEach(() => {
    mocks.projectId = "dst";
    mocks.canEdit = true;
    mocks.chipsProject = [];
    mocks.projects = [
      { project_id: "dst", name: "Destination" },
      { project_id: "src", name: "Source lab" },
      { project_id: "other", name: "Other lab" },
    ];
    mocks.chips = { src: ["chipA", "chipB"], other: ["chipA", "chipC"] };
    mocks.imports = importRecords;
    mocks.preview.mockResolvedValue({ data: previewResponse });
    mocks.apply.mockResolvedValue({ data: applyResponse });
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
  });

  it("requires a source project and chip before previewing", async () => {
    renderPanel();

    fireEvent.click(screen.getByRole("button", { name: "Preview import" }));

    expect(await screen.findByText("Choose a source project.")).toBeInTheDocument();
    expect(screen.getByText("Choose a source chip.")).toBeInTheDocument();
    expect(mocks.preview).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("imports everything with the defaults without opening the advanced options", async () => {
    renderPanel();
    expect(screen.getByRole("heading", { name: "Import calibration data" })).toBeInTheDocument();
    expect(screen.getByText("Destination: Destination")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Advanced options" })).toHaveAttribute(
      "aria-expanded",
      "false",
    );
    expect(screen.getByLabelText("Destination chip")).not.toBeVisible();
    expect(screen.queryByRole("list", { name: "Customized options" })).not.toBeInTheDocument();
    await expectNoA11yViolations();

    selectSource();
    const preview = await previewImport();
    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item" }));

    await waitFor(() =>
      expect(mocks.apply).toHaveBeenCalledWith({
        projectId: "dst",
        data: {
          source_project_id: "src",
          source_chip_id: "chipA",
          target_chip_id: null,
          include_chip_metadata: true,
          include_parameters: true,
          qids: [],
          coupling_ids: [],
          parameter_names: [],
          conflict_policy: "skip",
          preview_token: "token-1",
        },
      }),
    );
    expect(await screen.findByText(/^Imported 1 item/)).toBeInTheDocument();
  });

  it("selects the only source project and its only chip, and previews them", async () => {
    mocks.projects = mocks.projects.slice(0, 2);
    mocks.chips = { src: ["chipA"] };
    renderPanel();

    expect(screen.getByLabelText("Source project")).toHaveValue("src");
    expect(screen.getByLabelText("Source chip")).toHaveValue("chipA");
    const preview = await previewImport();

    expect(mocks.preview.mock.calls[0][0].data).toMatchObject({
      source_project_id: "src",
      source_chip_id: "chipA",
    });
    expect(within(preview).getByRole("button", { name: "Import 1 item" })).toBeEnabled();
  });

  it("resets the chip when the source project changes and selects a new only chip", () => {
    mocks.chips = { src: ["chipA", "chipB"], other: ["chipC"] };
    renderPanel();
    selectSource();

    fireEvent.change(screen.getByLabelText("Source project"), { target: { value: "other" } });
    expect(screen.getByLabelText("Source chip")).toHaveValue("chipC");

    // chipA exists in the source project again, but the earlier choice was reset.
    fireEvent.change(screen.getByLabelText("Source project"), { target: { value: "src" } });
    expect(screen.getByLabelText("Source chip")).toHaveValue("");
  });

  it("clears a chip error once the chip is selected automatically", async () => {
    mocks.chips = { src: [] };
    const view = renderPanel();
    fireEvent.change(screen.getByLabelText("Source project"), { target: { value: "src" } });
    expect(screen.getByRole("option", { name: "No chips available" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Preview import" }));
    expect(await screen.findByText("Choose a source chip.")).toBeInTheDocument();

    mocks.chips = { src: ["chipA"] };
    view.rerender();

    expect(screen.getByLabelText("Source chip")).toHaveValue("chipA");
    expect(screen.queryByText("Choose a source chip.")).not.toBeInTheDocument();
  });

  it("lists customized options while collapsed and resets them without the source", async () => {
    renderPanel();
    selectSource();
    openAdvanced();
    fireEvent.change(screen.getByLabelText("Destination chip"), { target: { value: "chipZ" } });
    fireEvent.change(screen.getByLabelText("When the destination differs"), {
      target: { value: "overwrite" },
    });
    fireEvent.click(screen.getByLabelText("Chip metadata (size and topology)"));
    fireEvent.change(screen.getByLabelText("Qubit IDs"), { target: { value: "0 1" } });
    await expectNoA11yViolations();

    openAdvanced();
    const summary = screen.getByRole("list", { name: "Customized options" });
    expect(
      within(summary)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual([
      "Destination chip: chipZ",
      "Overwrite conflicting values",
      "Chip metadata: new chip only",
      "Qubit IDs: 2 selected",
    ]);
    await expectNoA11yViolations();

    openAdvanced();
    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));

    expect(screen.getByLabelText("Destination chip")).toHaveValue("");
    expect(screen.getByLabelText("When the destination differs")).toHaveValue("skip");
    expect(screen.getByLabelText("Chip metadata (size and topology)")).toBeChecked();
    expect(screen.getByLabelText("Qubit IDs")).toHaveValue("");
    expect(screen.getByLabelText("Source project")).toHaveValue("src");
    expect(screen.getByLabelText("Source chip")).toHaveValue("chipA");
    openAdvanced();
    expect(screen.queryByRole("list", { name: "Customized options" })).not.toBeInTheDocument();
  });

  it("opens the advanced options when one of them is invalid on submit", async () => {
    renderPanel();
    selectSource();
    openAdvanced();
    const target = screen.getByLabelText("Destination chip");
    fireEvent.change(target, { target: { value: "../chip" } });
    openAdvanced();
    expect(target).not.toBeVisible();

    fireEvent.click(screen.getByRole("button", { name: "Preview import" }));

    await waitFor(() => expect(target).toBeVisible());
    expect(target).toHaveAttribute("aria-invalid", "true");
    await waitFor(() => expect(target).toHaveFocus());
    expect(mocks.preview).not.toHaveBeenCalled();
  });

  it("summarizes the preview and keeps its warnings while the details are collapsed", async () => {
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        target_chip_id: "chipZ",
        target_chip_exists: false,
        items: [
          ...previewResponse.items,
          {
            target_type: "qubit",
            qid: "3",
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
    const preview = await previewImport();

    expect(preview).toHaveTextContent("Source lab / chipAtoDestination / chipZ");
    expect(within(preview).getByText("New chip")).toBeInTheDocument();
    expect(within(preview).getByText("Policy: Skip conflicting values")).toBeInTheDocument();
    const counts = within(preview).getByRole("list", { name: "Preview counts" });
    expect(
      within(counts)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["Import 1", "Conflict 1", "Unchanged 1", "Missing 0"]);
    expect(within(preview).getByRole("note")).toBeVisible();
    expect(within(preview).getByRole("alert")).toBeVisible();
    expect(within(preview).queryByRole("table")).not.toBeInTheDocument();
    await expectNoA11yViolations();

    openDetails(preview);
    expect(within(preview).getByRole("table")).toBeInTheDocument();
    expect(within(preview).getByRole("button", { name: "View detailed changes" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("renders large previews one page at a time and restarts paging on a new filter", async () => {
    const items = Array.from({ length: 120 }, (_, index) => ({
      target_type: "qubit" as const,
      qid: String(index),
      parameter_name: "t1",
      action: index < 60 ? ("import" as const) : ("unchanged" as const),
      source_value: index,
    }));
    mocks.preview.mockResolvedValue({
      data: {
        ...previewResponse,
        counts: { import_count: 60, unchanged_count: 60, conflict_count: 0, missing_count: 0 },
        items,
      },
    });
    renderPanel();
    selectSource();
    const preview = await previewImport();
    expect(within(preview).getByRole("button", { name: "Import 60 items" })).toBeEnabled();
    openDetails(preview);
    const rows = () => within(preview).getAllByRole("row").length - 1;

    expect(within(preview).getByText("Showing 1–50 of 120")).toBeInTheDocument();
    expect(rows()).toBe(50);
    expect(within(preview).getByRole("button", { name: "Previous" })).toBeDisabled();
    fireEvent.click(within(preview).getByRole("button", { name: "Next" }));
    fireEvent.click(within(preview).getByRole("button", { name: "Next" }));
    expect(within(preview).getByText("Showing 101–120 of 120")).toBeInTheDocument();
    expect(rows()).toBe(20);
    expect(within(preview).getByRole("button", { name: "Next" })).toBeDisabled();

    fireEvent.click(within(preview).getByRole("button", { name: "Import 60" }));
    expect(within(preview).getByText("Showing 1–50 of 60")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("collapses the history for editors but still surfaces unfinished imports", () => {
    mocks.imports = [...importRecords, { ...importRecords[1], import_id: "x", status: "failed" }];
    renderPanel();
    const history = screen.getByRole("region", { name: "Recent imports" });

    expect(within(history).queryByRole("table")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Import history" })).not.toBeInTheDocument();
    expect(within(history).getByText("Failed 1")).toBeVisible();
    expect(within(history).getByText("Running 1")).toBeVisible();
    expect(within(history).getByText(/^Latest: Source lab \/ chipA into chipA/)).toBeVisible();

    fireEvent.click(within(history).getByRole("button", { name: "Show history" }));
    expect(within(history).getByRole("table")).toBeVisible();
    expect(within(history).getByRole("region", { name: "Import history" })).toHaveAttribute(
      "tabindex",
      "0",
    );
    expect(within(history).getByRole("button", { name: "Hide history" })).toHaveAttribute(
      "aria-expanded",
      "true",
    );
  });

  it("says when nothing was imported yet", () => {
    mocks.imports = [];
    renderPanel();

    expect(screen.getByText("No imports into this project yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show history" })).not.toBeInTheDocument();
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
    openAdvanced();
    fireEvent.change(screen.getByLabelText("Qubit IDs"), { target: { value: "0, 1 0" } });

    fireEvent.click(screen.getByRole("button", { name: "Preview import" }));

    const preview = await screen.findByRole("region", { name: "Import preview" });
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
    openDetails(preview);
    expect(within(preview).getByText("5 GHz")).toBeInTheDocument();
    expect(within(preview).getByRole("note")).toHaveTextContent("1 destination value(s)");
    await expectNoA11yViolations();

    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item" }));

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
    const preview = await previewImport();

    fireEvent.change(screen.getByLabelText("When the destination differs"), {
      target: { value: "overwrite" },
    });

    expect(
      await within(preview).findByText("The selection changed. Preview again before importing."),
    ).toBeInTheDocument();
    expect(within(preview).getByRole("button", { name: "Import 1 item" })).toBeDisabled();
  });

  it("filters preview rows by action", async () => {
    renderPanel();
    selectSource();
    const preview = await previewImport();

    openDetails(preview);
    fireEvent.click(within(preview).getByRole("button", { name: "Conflict 1" }));

    expect(within(preview).getByText("t1")).toBeInTheDocument();
    expect(within(preview).queryByText("qubit_frequency")).not.toBeInTheDocument();
  });

  it("drops a preview when the active project changes, so it never imports elsewhere", async () => {
    const view = renderPanel();
    selectSource();
    await previewImport();

    mocks.projectId = "other";
    view.rerender();

    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
    expect(screen.getByLabelText("Source project")).toHaveValue("");
    expect(mocks.apply).not.toHaveBeenCalled();
  });

  it("hides the preview and its import action when edit permission is lost", async () => {
    const view = renderPanel();
    selectSource();
    await previewImport();

    mocks.canEdit = false;
    view.rerender();

    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Import \d/ })).not.toBeInTheDocument();
    expect(mocks.apply).not.toHaveBeenCalled();
  });

  it("explains an over-long selection list next to its field", async () => {
    renderPanel();
    selectSource();
    openAdvanced();
    const qids = screen.getByLabelText("Qubit IDs");
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");
    fireEvent.change(qids, { target: { value: tooMany } });

    fireEvent.click(screen.getByRole("button", { name: "Preview import" }));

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
    const preview = await previewImport();

    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item" }));

    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ["imports", "dst"] }));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/chips"] });
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    // The failed import may have written values, so its preview no longer describes them.
    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();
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
    const preview = await previewImport();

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
    const preview = await previewImport();

    // The invalid value makes the server refuse the whole import, so it cannot be confirmed.
    expect(within(preview).getByRole("button", { name: "Import 1 item" })).toBeDisabled();
    expect(within(preview).getByRole("alert")).toBeVisible();
    expect(within(preview).getByRole("note")).toHaveTextContent(
      "1 destination value(s) differ from the source and will be overwritten. 1 value(s) in an incompatible unit are always kept.",
    );
    openDetails(preview);
    expect(
      within(preview).getByText("Source unit 'GHz' cannot replace destination unit 'us'"),
    ).toBeInTheDocument();
    expect(within(preview).getByText("Parameter measurement must be finite")).toBeInTheDocument();
    expect(within(preview).getByRole("alert")).toHaveTextContent(
      "Import blocked: 1 selected value(s) cannot be imported",
    );
    await expectNoA11yViolations();
  });

  it.each([
    { policy: "overwrite" as const, enabled: false },
    { policy: "skip" as const, enabled: true },
  ])(
    "handles an invalid value on a conflict under the $policy policy",
    async ({ policy, enabled }) => {
      mocks.preview.mockResolvedValue({
        data: {
          ...previewResponse,
          conflict_policy: policy,
          items: [
            previewResponse.items[0],
            {
              ...previewResponse.items[1],
              source_value: "NaN",
              problem: "Parameter measurement must be finite",
            },
          ],
        },
      });
      renderPanel();
      selectSource();
      fireEvent.change(screen.getByLabelText("When the destination differs"), {
        target: { value: policy },
      });
      const preview = await previewImport();

      const confirm = within(preview).getByRole("button", { name: "Import 1 item" });
      if (enabled) {
        expect(confirm).toBeEnabled();
        expect(within(preview).queryByRole("alert")).not.toBeInTheDocument();
        expect(
          within(preview).getByText(/^1 invalid source value\(s\).* will not be written\.$/),
        ).toBeVisible();
      } else {
        expect(confirm).toBeDisabled();
        expect(within(preview).getByRole("alert")).toHaveTextContent(/^Import blocked: 1 /);
        expect(within(preview).queryByText(/will be overwritten/)).not.toBeInTheDocument();
      }
    },
  );

  it("says that an import with new values also repairs an earlier interrupted one", async () => {
    mocks.preview.mockResolvedValue({ data: { ...previewResponse, repair_count: 1 } });
    renderPanel();
    selectSource();
    const preview = await previewImport();

    expect(
      within(preview).getByText(
        "This import will also complete unfinished records left by an earlier interrupted import.",
      ),
    ).toBeVisible();
    expect(within(preview).queryByText(/^No new values/)).not.toBeInTheDocument();
    expect(within(preview).queryByRole("table")).not.toBeInTheDocument();
    expect(within(preview).getByRole("button", { name: "Import 1 item" })).toBeEnabled();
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
    const preview = await previewImport();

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
    const preview = await previewImport();

    expect(within(preview).getByRole("button", { name: "Nothing to import" })).toBeDisabled();
  });

  it("shows the import history but no form to viewers", async () => {
    mocks.canEdit = false;
    renderPanel();

    expect(
      screen.getByText(
        "Editors and owners of this project can import from other projects and ZIP files.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("form")).not.toBeInTheDocument();
    const history = screen.getByRole("region", { name: "Recent imports" });
    expect(within(history).getByText(/Source lab/)).toBeInTheDocument();
    // An import interrupted before its final record still shows as running.
    expect(within(history).getByText("Running")).toBeInTheDocument();
    expect(within(history).getByRole("table")).toBeVisible();
    await expectNoA11yViolations();
  });
});

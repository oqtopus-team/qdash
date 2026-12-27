import { QueryClient, QueryClientProvider, useMutation } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectImportPanel } from "@/features/project-import/ProjectImportPanel";
import { formatDateTime } from "@/lib/utils/datetime";
import type {
  BodyPreviewProjectArchiveImport,
  ProjectArchiveImportApplyRequest,
  ProjectArchiveImportOptions,
  ProjectArchiveImportPreviewResponse,
  ProjectImportRecordResponse,
} from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  upload: vi.fn(),
  repreview: vi.fn(),
  apply: vi.fn(),
  projectPreview: vi.fn(),
  projects: [] as { project_id: string; name: string }[],
  imports: [] as Partial<ProjectImportRecordResponse>[],
  toastSuccess: vi.fn(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: "dst", canEdit: true, projects: mocks.projects }),
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.toastSuccess, error: vi.fn() }),
}));

vi.mock("@/client/chip/chip", () => ({
  getListChipsQueryKey: () => ["/chips"],
  useListChips: () => ({
    data: { data: { chips: [{ chip_id: "chipA" }] } },
    isLoading: false,
    isError: false,
  }),
}));

vi.mock("@/client/projects/projects", () => ({
  getListProjectImportsQueryKey: (projectId: string) => ["imports", projectId],
  useListProjectImports: () => ({
    data: { data: { imports: mocks.imports } },
    isLoading: false,
    isError: false,
  }),
  usePreviewProjectImport: () => useMutation({ mutationFn: mocks.projectPreview }),
  useApplyProjectImport: () => useMutation({ mutationFn: vi.fn() }),
  usePreviewProjectArchiveImport: () =>
    useMutation({
      mutationFn: (variables: { projectId: string; data: BodyPreviewProjectArchiveImport }) =>
        mocks.upload(variables),
    }),
  useRepreviewProjectArchiveImport: () =>
    useMutation({
      mutationFn: (variables: {
        projectId: string;
        archiveId: string;
        data: ProjectArchiveImportOptions;
      }) => mocks.repreview(variables),
    }),
  useApplyProjectArchiveImport: () =>
    useMutation({
      mutationFn: (variables: { projectId: string; data: ProjectArchiveImportApplyRequest }) =>
        mocks.apply(variables),
    }),
}));

const EXPORTED_AT = "2026-12-20T01:00:00Z";
const EXPIRED = "The uploaded ZIP file has expired. Preview the ZIP file again before importing.";

const defaultOptions: ProjectArchiveImportOptions = {
  target_chip_id: null,
  include_chip_metadata: true,
  include_parameters: true,
  qids: [],
  coupling_ids: [],
  parameter_names: [],
  conflict_policy: "skip",
};

// The exporting deployment's project ID is also the ID of an unrelated local project.
const previewResponse: ProjectArchiveImportPreviewResponse = {
  destination_project_id: "dst",
  source_project_id: "src",
  source_chip_id: "chipA",
  target_chip_id: "chipA",
  target_chip_exists: true,
  conflict_policy: "skip",
  counts: { import_count: 1, unchanged_count: 0, conflict_count: 0, missing_count: 0 },
  repair_count: 0,
  preview_token: "token-1",
  items: [
    {
      target_type: "qubit",
      qid: "0",
      parameter_name: "t1",
      action: "import",
      source_value: 40,
      source_unit: "us",
    },
  ],
  archive_id: "archive-1",
  source_kind: "archive",
  source_namespace: "lab-b",
  archive_digest: "abc",
  exported_at: EXPORTED_AT,
  source_qdash_version: "1.13.0",
};

function apiError(status: number, detail: string) {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data: { detail } },
  });
}

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ProjectImportPanel />
    </QueryClientProvider>,
  );
}

function chooseFile(file = new File(["zip"], "chipA.qdash.zip", { type: "application/zip" })) {
  fireEvent.change(screen.getByLabelText("Calibration ZIP file"), { target: { files: [file] } });
  return file;
}

function clickPreview() {
  fireEvent.click(screen.getByRole("button", { name: "Preview import" }));
}

async function previewArchive() {
  clickPreview();
  return screen.findByRole("region", { name: "Import preview" });
}

function overwriteConflicts() {
  fireEvent.change(screen.getByLabelText("When the destination differs"), {
    target: { value: "overwrite" },
  });
}

describe("ProjectImportPanel with a ZIP file", () => {
  beforeEach(() => {
    mocks.projects = [
      { project_id: "dst", name: "Destination" },
      { project_id: "src", name: "Unrelated local lab" },
    ];
    mocks.imports = [];
    mocks.upload.mockResolvedValue({ data: previewResponse });
    mocks.repreview.mockResolvedValue({
      data: { ...previewResponse, conflict_policy: "overwrite", preview_token: "token-2" },
    });
    mocks.apply.mockResolvedValue({
      data: {
        source_chip_id: "chipA",
        target_chip_id: "chipA",
        counts: { applied_count: 1, skipped_count: 0 },
      },
    });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("starts with another project when one exists and switches the source fields", async () => {
    renderPanel();
    expect(screen.getByRole("radio", { name: "Another project" })).toBeChecked();
    expect(screen.getByLabelText("Source project")).toBeInTheDocument();
    expect(screen.queryByLabelText("Calibration ZIP file")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));

    expect(screen.queryByLabelText("Source project")).not.toBeInTheDocument();
    const input = screen.getByLabelText("Calibration ZIP file");
    expect(input).toHaveAttribute("accept", ".zip,application/zip");
    expect(input).toHaveAccessibleDescription(/\.qdash\.zip calibration snapshot.*up to 20 MB/);
    await expectNoA11yViolations();
  });

  it("offers only the ZIP file when there is no other project", async () => {
    mocks.projects = mocks.projects.slice(0, 1);
    renderPanel();

    expect(screen.getByRole("radio", { name: "ZIP file" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Another project" })).toBeDisabled();
    expect(screen.getByText("You have no other project to import from.")).toBeVisible();
    chooseFile();
    expect(await previewArchive()).toBeVisible();
    await expectNoA11yViolations();
  });

  it("requires a file and rejects one over 20 MB as soon as it is chosen", async () => {
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    clickPreview();
    expect(await screen.findByText("Choose a ZIP file.")).toBeVisible();
    expect(screen.getByLabelText("Calibration ZIP file")).toHaveAttribute("aria-invalid", "true");
    await expectNoA11yViolations();

    chooseFile(new File([new Uint8Array(20 * 1024 * 1024 + 1)], "big.zip"));
    expect(await screen.findByText("Choose a ZIP file of at most 20 MB.")).toBeVisible();
    clickPreview();

    chooseFile();
    await waitFor(() =>
      expect(screen.queryByText("Choose a ZIP file of at most 20 MB.")).not.toBeInTheDocument(),
    );
    expect(screen.getByText(/^Selected:/)).toHaveTextContent("Selected: chipA.qdash.zip (3 B)");
    expect(mocks.upload).not.toHaveBeenCalled();
  });

  it("uploads once, previews other options without uploading, and imports the preview", async () => {
    const invalidate = vi.spyOn(QueryClient.prototype, "invalidateQueries");
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    const file = chooseFile();
    const first = await previewArchive();
    expect(mocks.upload).toHaveBeenCalledWith({
      projectId: "dst",
      data: { file, options: JSON.stringify(defaultOptions) },
    });

    overwriteConflicts();
    expect(within(first).getByRole("button", { name: "Import 1 item" })).toBeDisabled();
    clickPreview();
    await waitFor(() =>
      expect(mocks.repreview).toHaveBeenCalledWith({
        projectId: "dst",
        archiveId: "archive-1",
        data: { ...defaultOptions, conflict_policy: "overwrite" },
      }),
    );
    const second = await screen.findByRole("region", { name: "Import preview" });
    expect(mocks.upload).toHaveBeenCalledOnce();

    fireEvent.click(within(second).getByRole("button", { name: "Import 1 item" }));
    await waitFor(() =>
      expect(mocks.apply).toHaveBeenCalledWith({
        projectId: "dst",
        data: {
          ...defaultOptions,
          conflict_policy: "overwrite",
          archive_id: "archive-1",
          preview_token: "token-2",
        },
      }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Imported 1 item(s) from chipA into chipA.",
    );
    expect(mocks.toastSuccess).toHaveBeenCalledWith("Imported 1 item(s)");
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["imports", "dst"] });
    expect(invalidate).toHaveBeenCalledWith({ queryKey: ["/chips"] });
    invalidate.mockRestore();

    // The server removed the archive with the import, so the file is uploaded again.
    await previewArchive();
    expect(mocks.upload).toHaveBeenCalledTimes(2);
    expect(mocks.repreview).toHaveBeenCalledOnce();
  });

  it("describes the archive without naming a local project that has the same ID", async () => {
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    const preview = await previewArchive();

    expect(within(preview).getByText("ZIP")).toBeVisible();
    expect(preview).toHaveTextContent("src / chipAtoDestination / chipA");
    expect(preview).not.toHaveTextContent("Unrelated local lab");
    expect(within(preview).getByText(`Exported ${formatDateTime(EXPORTED_AT)}`)).toBeVisible();
    await expectNoA11yViolations();
  });

  it("uploads the file again when the staged archive expired before another preview", async () => {
    mocks.repreview.mockRejectedValue(apiError(404, "The uploaded archive was not found"));
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    const file = chooseFile();
    await previewArchive();

    overwriteConflicts();
    clickPreview();

    await waitFor(() => expect(mocks.upload).toHaveBeenCalledTimes(2));
    expect(mocks.upload).toHaveBeenLastCalledWith({
      projectId: "dst",
      data: {
        file,
        options: JSON.stringify({ ...defaultOptions, conflict_policy: "overwrite" }),
      },
    });
    expect(await screen.findByRole("region", { name: "Import preview" })).toBeVisible();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("keeps the staged archive when another preview fails for another reason", async () => {
    mocks.repreview.mockRejectedValueOnce(apiError(422, "The selection is too large"));
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    await previewArchive();

    clickPreview();
    expect(await screen.findByRole("alert")).toHaveTextContent("The selection is too large");
    await previewArchive();

    expect(mocks.repreview).toHaveBeenCalledTimes(2);
    expect(mocks.upload).toHaveBeenCalledOnce();
  });

  it.each([
    [409, "Another import is writing this chip"],
    [413, "The archive is larger than 20 MB"],
    [422, "The archive is not valid: it is not a ZIP file"],
  ])("shows a %i from the upload and uploads again on the next preview", async (status, detail) => {
    mocks.upload.mockRejectedValueOnce(apiError(status, detail));
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    clickPreview();

    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();

    await previewArchive();
    expect(mocks.upload).toHaveBeenCalledTimes(2);
    expect(mocks.repreview).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("asks for a new preview when the archive expired before the import", async () => {
    mocks.apply.mockRejectedValue(apiError(404, "Not found"));
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    const preview = await previewArchive();
    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item" }));

    expect(await screen.findByText(EXPIRED)).toBeVisible();
    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();
    await previewArchive();
    expect(mocks.upload).toHaveBeenCalledTimes(2);
    expect(mocks.repreview).not.toHaveBeenCalled();
  });

  it("shows why an import was refused and previews the staged archive again", async () => {
    const detail = "The source or destination changed since the preview; preview again";
    mocks.apply.mockRejectedValue(apiError(409, detail));
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    const preview = await previewArchive();
    fireEvent.click(within(preview).getByRole("button", { name: "Import 1 item" }));

    expect(await screen.findByRole("alert")).toHaveTextContent(detail);
    await previewArchive();
    expect(mocks.repreview).toHaveBeenCalledOnce();
    expect(mocks.upload).toHaveBeenCalledOnce();
  });

  it("drops the preview and the staged archive when another file is chosen", async () => {
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    await previewArchive();

    const other = chooseFile(new File(["other"], "chipB.qdash.zip"));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument(),
    );
    await previewArchive();

    expect(mocks.upload).toHaveBeenCalledTimes(2);
    expect(mocks.upload.mock.calls[1][0].data.file).toBe(other);
    expect(mocks.repreview).not.toHaveBeenCalled();
  });

  it("drops the preview and the file when the source switches", async () => {
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    await previewArchive();

    fireEvent.click(screen.getByRole("radio", { name: "Another project" }));
    expect(screen.queryByRole("region", { name: "Import preview" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    expect(screen.queryByText(/^Selected:/)).not.toBeInTheDocument();
    clickPreview();
    expect(await screen.findByText("Choose a ZIP file.")).toBeVisible();
    expect(mocks.repreview).not.toHaveBeenCalled();
  });

  it("keeps the source and the file when the options are reset", () => {
    renderPanel();
    fireEvent.click(screen.getByRole("radio", { name: "ZIP file" }));
    chooseFile();
    fireEvent.click(screen.getByRole("button", { name: "Advanced options" }));
    overwriteConflicts();
    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));

    expect(screen.getByLabelText("When the destination differs")).toHaveValue("skip");
    expect(screen.getByRole("radio", { name: "ZIP file" })).toBeChecked();
    expect(screen.getByText(/^Selected:/)).toHaveTextContent("chipA.qdash.zip");
  });

  it("marks archive imports in the history and names projects only for local ones", async () => {
    const record = {
      source_project_id: "src",
      source_chip_id: "chipA",
      target_chip_id: "chipA",
      actor: "alice",
      imported_at: "2026-12-21T01:00:00Z",
      counts: { applied_count: 1, skipped_count: 0 },
    };
    mocks.imports = [
      { ...record, import_id: "1", source_kind: "archive", exported_at: EXPORTED_AT },
      { ...record, import_id: "2", source_kind: "project", exported_at: null },
    ];
    renderPanel();
    const history = screen.getByRole("region", { name: "Recent imports" });
    expect(within(history).getByText(/^Latest:/)).toHaveTextContent(
      "Latest: ZIP src / chipA into chipA",
    );

    fireEvent.click(within(history).getByRole("button", { name: "Show history" }));
    const [, archiveRow, projectRow] = within(history).getAllByRole("row");
    expect(within(archiveRow).getByText("ZIP")).toBeVisible();
    expect(archiveRow).toHaveTextContent("src / chipA");
    expect(archiveRow).not.toHaveTextContent("Unrelated local lab");
    expect(archiveRow).toHaveTextContent(`Exported ${formatDateTime(EXPORTED_AT)}`);
    expect(within(projectRow).queryByText("ZIP")).not.toBeInTheDocument();
    expect(projectRow).toHaveTextContent("Unrelated local lab / chipA");
    expect(projectRow).not.toHaveTextContent("Exported");
    await expectNoA11yViolations();
  });
});

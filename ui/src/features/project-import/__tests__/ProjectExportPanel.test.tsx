import { QueryClient, QueryClientProvider, useMutation } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectExportPanel } from "@/features/project-import/ProjectExportPanel";
import type { ProjectExportRequest } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({
  exportCalibration: vi.fn(),
  saveBlob: vi.fn(),
  projectId: "lab" as string | null,
  chips: { chipIds: [] as string[], isLoading: false, isError: false },
  chipsProject: vi.fn(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    projectId: mocks.projectId,
    role: "viewer",
    canEdit: false,
    projects: [{ project_id: "lab", name: "Lab A" }],
  }),
}));

vi.mock("@/client/chip/chip", () => ({
  useListChips: (options: { request?: { headers?: Record<string, string> } }) => {
    mocks.chipsProject(options.request?.headers?.["X-Project-Id"]);
    const { chipIds, isLoading, isError } = mocks.chips;
    const loaded = !isLoading && !isError;
    return {
      data: loaded ? { data: { chips: chipIds.map((chip_id) => ({ chip_id })) } } : undefined,
      isLoading,
      isError,
    };
  },
}));

vi.mock("@/client/projects/projects", () => ({
  useExportProjectCalibration: () =>
    useMutation({
      mutationFn: (variables: { projectId: string; data: ProjectExportRequest }) =>
        mocks.exportCalibration(variables),
    }),
}));

vi.mock("@/lib/utils/download", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/utils/download")>()),
  saveBlob: mocks.saveBlob,
}));

const archive = new Blob(["zip"], { type: "application/zip" });

function renderPanel() {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ProjectExportPanel />
    </QueryClientProvider>,
  );
}

function download() {
  fireEvent.click(screen.getByRole("button", { name: "Download ZIP" }));
}

function toggleAdvanced() {
  fireEvent.click(screen.getByRole("button", { name: "Advanced options" }));
}

describe("ProjectExportPanel", () => {
  beforeEach(() => {
    mocks.projectId = "lab";
    mocks.chips = { chipIds: ["chipA"], isLoading: false, isError: false };
    mocks.exportCalibration.mockResolvedValue({
      data: archive,
      headers: { "content-disposition": 'attachment; filename="server-name.qdash.zip"' },
    });
  });

  afterEach(() => {
    cleanup();
    vi.resetAllMocks();
  });

  it("lets a viewer download everything from the only chip", async () => {
    renderPanel();
    expect(screen.getByRole("heading", { name: "Export calibration data" })).toBeVisible();
    expect(screen.getByText("Project: Lab A")).toBeVisible();
    expect(screen.getByLabelText("Chip")).toHaveValue("chipA");
    expect(mocks.chipsProject).toHaveBeenCalledWith("lab");
    expect(screen.getByLabelText("Qubit IDs")).not.toBeVisible();
    await expectNoA11yViolations();

    download();

    await waitFor(() =>
      expect(mocks.saveBlob).toHaveBeenCalledWith(archive, "server-name.qdash.zip"),
    );
    expect(mocks.exportCalibration).toHaveBeenCalledWith({
      projectId: "lab",
      data: {
        chip_id: "chipA",
        include_chip_metadata: true,
        include_parameters: true,
        qids: [],
        coupling_ids: [],
        parameter_names: [],
      },
    });
  });

  it("requires a choice between several chips and names the file after the chosen one", async () => {
    mocks.chips.chipIds = ["chipA", "chipB"];
    mocks.exportCalibration.mockResolvedValue({ data: archive, headers: {} });
    renderPanel();
    expect(screen.getByLabelText("Chip")).toHaveValue("");

    download();
    expect(await screen.findByText("Choose a chip.")).toBeVisible();
    expect(mocks.exportCalibration).not.toHaveBeenCalled();
    await expectNoA11yViolations();

    fireEvent.change(screen.getByLabelText("Chip"), { target: { value: "chipB" } });
    download();
    await waitFor(() => expect(mocks.saveBlob).toHaveBeenCalledWith(archive, "chipB.qdash.zip"));
  });

  it("disables the download without chips", () => {
    mocks.chips.chipIds = [];
    renderPanel();

    expect(screen.getByRole("option", { name: "No chips available" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Download ZIP" })).toBeDisabled();
  });

  it("tells a failed chip list from an empty one", () => {
    mocks.chips = { chipIds: [], isLoading: false, isError: true };
    renderPanel();

    expect(screen.getByRole("alert")).toHaveTextContent("Could not load the project's chips.");
    expect(screen.queryByRole("option", { name: "No chips available" })).not.toBeInTheDocument();
  });

  it("renders nothing without a project", () => {
    mocks.projectId = null;
    expect(renderPanel().container).toBeEmptyDOMElement();
  });

  it("filters the export, lists the filters while collapsed, and resets them", async () => {
    renderPanel();
    toggleAdvanced();
    expect(screen.queryByLabelText("Chip metadata (size and topology)")).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Qubit IDs"), { target: { value: "0, 1 0" } });
    fireEvent.change(screen.getByLabelText("Coupling IDs"), { target: { value: "0-1" } });
    fireEvent.change(screen.getByLabelText("Parameter names"), { target: { value: "t1" } });
    await expectNoA11yViolations();
    toggleAdvanced();

    const summary = screen.getByRole("list", { name: "Customized options" });
    expect(
      within(summary)
        .getAllByRole("listitem")
        .map((item) => item.textContent),
    ).toEqual(["Qubit IDs: 2 selected", "Coupling IDs: 1 selected", "Parameter names: 1 selected"]);

    download();
    await waitFor(() =>
      expect(mocks.exportCalibration).toHaveBeenCalledWith({
        projectId: "lab",
        data: {
          chip_id: "chipA",
          include_chip_metadata: true,
          include_parameters: true,
          qids: ["0", "1"],
          coupling_ids: ["0-1"],
          parameter_names: ["t1"],
        },
      }),
    );
    await screen.findByRole("button", { name: "Download ZIP" });

    toggleAdvanced();
    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(screen.getByLabelText("Qubit IDs")).toHaveValue("");
    expect(screen.getByLabelText("Chip")).toHaveValue("chipA");
    toggleAdvanced();
    expect(screen.queryByRole("list", { name: "Customized options" })).not.toBeInTheDocument();
  });

  it("exports only chip metadata without the calibration parameters", async () => {
    renderPanel();
    toggleAdvanced();
    expect(screen.getByLabelText("Calibration parameters")).toBeChecked();
    fireEvent.change(screen.getByLabelText("Qubit IDs"), { target: { value: "0" } });
    fireEvent.click(screen.getByLabelText("Calibration parameters"));
    expect(screen.queryByLabelText("Qubit IDs")).not.toBeInTheDocument();
    toggleAdvanced();
    const summary = screen.getByRole("list", { name: "Customized options" });
    expect(summary).toHaveTextContent(/^Calibration parameters excluded$/);

    download();

    await waitFor(() =>
      expect(mocks.exportCalibration).toHaveBeenCalledWith({
        projectId: "lab",
        data: {
          chip_id: "chipA",
          include_chip_metadata: true,
          include_parameters: false,
          qids: [],
          coupling_ids: [],
          parameter_names: [],
        },
      }),
    );
    await screen.findByRole("button", { name: "Download ZIP" });

    toggleAdvanced();
    fireEvent.click(screen.getByRole("button", { name: "Reset to defaults" }));
    expect(screen.getByLabelText("Calibration parameters")).toBeChecked();
  });

  it("opens the advanced options when a filter is too long", async () => {
    renderPanel();
    toggleAdvanced();
    const qids = screen.getByLabelText("Qubit IDs");
    const tooMany = Array.from({ length: 2049 }, (_, index) => String(index)).join(",");
    fireEvent.change(qids, { target: { value: tooMany } });
    toggleAdvanced();

    download();

    await waitFor(() => expect(qids).toBeVisible());
    expect(screen.getByText("Select at most 2048 entries.")).toBeVisible();
    expect(mocks.exportCalibration).not.toHaveBeenCalled();
    await expectNoA11yViolations();
  });

  it("shows the detail of a failed download, clears it on retry, and shows progress", async () => {
    mocks.exportCalibration.mockRejectedValueOnce(
      Object.assign(new Error("Request failed with status code 422"), {
        response: {
          status: 422,
          data: new Blob([JSON.stringify({ detail: "Chip 'chipA' has no qubit '99'" })], {
            type: "application/json",
          }),
        },
      }),
    );
    renderPanel();
    download();

    expect(await screen.findByRole("alert")).toHaveTextContent("Chip 'chipA' has no qubit '99'");
    expect(mocks.saveBlob).not.toHaveBeenCalled();
    await expectNoA11yViolations();

    let finish!: (response: unknown) => void;
    mocks.exportCalibration.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve;
      }),
    );
    download();
    expect(await screen.findByRole("button", { name: "Preparing ZIP…" })).toBeDisabled();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    finish({ data: archive, headers: {} });
    await waitFor(() => expect(mocks.saveBlob).toHaveBeenCalledOnce());
  });
});

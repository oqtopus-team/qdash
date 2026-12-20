import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { QubitGrid } from "../QubitGrid";

const { taskResults, downloadFiguresAsZip, toastError } = vi.hoisted(() => ({
  taskResults: { current: {} as Record<string, unknown> },
  downloadFiguresAsZip: vi.fn(),
  toastError: vi.fn(),
}));

const wideQubits = Object.fromEntries(
  Array.from({ length: 24 }, (_, index) => [
    index,
    { row: Math.floor(index / 12), col: index % 12 },
  ]),
);

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => ({
    muxSize: 2,
    regionSize: 4,
    hasMux: false,
    layoutType: "grid",
    showMuxBoundaries: false,
    qubits: wideQubits,
    gridSize: 12,
  }),
}));

vi.mock("@/hooks/useQubitTaskResults", () => ({
  useQubitTaskResults: () => ({
    data: { data: { result: taskResults.current } },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("@/hooks/useGridLayout", () => ({
  useGridLayout: () => ({
    containerRef: { current: null },
    cellSize: 40,
    isMobile: false,
    viewportHeight: 900,
    gap: 8,
    padding: 32,
  }),
}));

vi.mock("@/client/task-result/task-result", () => ({ downloadFiguresAsZip }));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ error: toastError }),
}));

vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ qid }: { qid: string }) => <img alt={`Result for QID ${qid}`} />,
}));

vi.mock("@/features/chip/modals/TaskHistoryModal", () => ({
  TaskHistoryModal: () => null,
}));

afterEach(cleanup);

beforeEach(() => {
  taskResults.current = {};
  downloadFiguresAsZip.mockReset();
  toastError.mockReset();
});

describe("QubitGrid locked view", () => {
  it("lets a wide non-square grid scroll instead of clipping its cells", () => {
    const { container } = render(
      <QubitGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckT1"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Lock" }));

    const grid = container.querySelector<HTMLElement>(".justify-center-safe > .grid");
    expect(grid?.style.gridTemplateColumns).toContain("repeat(12,");
    expect(grid?.style.gridTemplateRows).toContain("repeat(2,");
    const scroller = grid?.parentElement;
    expect(scroller).toHaveClass("overflow-auto");
    expect(scroller).toHaveClass("justify-center-safe");
    const outerContainer = scroller?.parentElement;
    expect(outerContainer).toHaveClass("overflow-hidden");
    const fullscreenButton = screen.getByRole("button", { name: "Fullscreen" });
    expect(outerContainer?.contains(fullscreenButton)).toBe(true);
    expect(scroller?.contains(fullscreenButton)).toBe(false);
  });
});

describe("QubitGrid artifact download", () => {
  it("reports a failed download in a toast and keeps the dialog and selection for a retry", async () => {
    taskResults.current = {
      "0": {
        status: "completed",
        figure_path: [],
        json_figure_path: [],
        raw_data_path: ["/raw/a.nc"],
      },
    };
    downloadFiguresAsZip.mockRejectedValueOnce({
      response: {
        data: new Blob([JSON.stringify({ detail: "Archive too large" })]),
      },
    });
    const alertSpy = vi.spyOn(window, "alert").mockImplementation(() => undefined);

    render(
      <QubitGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckT1"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    fireEvent.click(screen.getByTitle("Select figures to download"));
    expect(screen.getByText("1 / 1 selected")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Download" }));
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(within(dialog).getByRole("button", { name: "Download" }));

    await waitFor(() => expect(toastError).toHaveBeenCalledWith("Archive too large"));
    expect(alertSpy).not.toHaveBeenCalled();
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("1 / 1 selected")).toBeInTheDocument();
    const retry = within(screen.getByRole("dialog")).getByRole("button", {
      name: "Download",
    });
    expect(retry).toBeEnabled();

    downloadFiguresAsZip.mockResolvedValueOnce({ data: new Blob(["zip"]) });
    const createObjectURL = vi.fn(() => "blob:zip");
    const revokeObjectURL = vi.fn();
    Object.assign(window.URL, { createObjectURL, revokeObjectURL });
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    fireEvent.click(retry);

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    expect(downloadFiguresAsZip).toHaveBeenCalledTimes(2);
    expect(downloadFiguresAsZip).toHaveBeenLastCalledWith(
      expect.objectContaining({ paths: ["/raw/a.nc"] }),
      { responseType: "blob" },
    );
    expect(click).toHaveBeenCalled();
    click.mockRestore();
    alertSpy.mockRestore();
  });
});

describe("QubitGrid display mode", () => {
  it("shows figures by default on small cells and switches to status tiles", async () => {
    taskResults.current = {
      "0": { status: "completed", figure_path: ["/fig/0.png"] },
      "1": { status: "failed", figure_path: ["/fig/1.png"] },
    };
    const { container } = render(
      <QubitGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckT1"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    // The mocked layout gives 40px cells, below the old 50px figure threshold.
    const switcher = screen.getByRole("tablist", { name: "Grid display" });
    expect(within(switcher).getByRole("tab", { name: "Figures" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("img", { name: "Result for QID 0" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Result for QID 1" })).toBeInTheDocument();
    await expectNoA11yViolations(container);

    fireEvent.click(within(switcher).getByRole("tab", { name: "Status" }));

    expect(screen.queryByRole("img", { name: /Result for QID/ })).not.toBeInTheDocument();
    const failedTile = screen.getByRole("button", { name: "Qubit 1: failed" });
    expect(failedTile.tagName).toBe("BUTTON");
    expect(failedTile).toHaveClass("bg-error");
    await expectNoA11yViolations(container);

    fireEvent.click(within(switcher).getByRole("tab", { name: "Figures" }));
    expect(screen.getByRole("img", { name: "Result for QID 1" })).toBeInTheDocument();
  });
});

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { CouplingGrid } from "../CouplingGrid";

const { taskResults, downloadFiguresAsZip, getTaskResultFigure, toastError } = vi.hoisted(() => ({
  getTaskResultFigure: vi.fn(),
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
    couplings: [[0, 1]],
    gridSize: 12,
  }),
}));

vi.mock("@/hooks/useCouplingTaskResults", () => ({
  useCouplingTaskResults: () => ({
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

vi.mock("@/client/task-result/task-result", () => ({
  downloadFiguresAsZip,
  getTaskResultFigure,
}));

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ error: toastError }),
}));

vi.mock("@/components/charts/TaskFigure", () => ({
  TaskFigure: ({ qid }: { qid: string }) => <img alt={`Result for QID ${qid}`} />,
}));

vi.mock("@/features/chip/modals/CouplingTaskHistoryModal", () => ({
  CouplingTaskHistoryModal: () => null,
}));

afterEach(cleanup);

beforeEach(() => {
  taskResults.current = {};
  downloadFiguresAsZip.mockReset();
  getTaskResultFigure.mockReset();
  toastError.mockReset();
});

describe("CouplingGrid locked view", () => {
  it("wraps the locked grid in a scroller so overflowing cells stay reachable", () => {
    const { container } = render(
      <CouplingGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckZX90"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Lock" }));

    const scroller = container.querySelector<HTMLElement>(".overflow-auto.justify-center-safe");
    expect(scroller).not.toBeNull();
    const outerContainer = scroller?.parentElement;
    expect(outerContainer).toHaveClass("overflow-hidden");
    const fullscreenButton = screen.getByRole("button", { name: "Fullscreen" });
    expect(outerContainer?.contains(fullscreenButton)).toBe(true);
    expect(scroller?.firstElementChild).toHaveClass("relative", "flex-shrink-0");
    expect(scroller?.contains(fullscreenButton)).toBe(false);
  });
});

describe("CouplingGrid artifact download", () => {
  it("reports a failed download in a toast and keeps the dialog and selection for a retry", async () => {
    taskResults.current = {
      "0-1": {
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
      <CouplingGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckZX90"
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

describe("CouplingGrid figures", () => {
  const renderGrid = () =>
    render(
      <CouplingGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckZX90"
        selectedDate="latest"
        gridSize={12}
      />,
    );

  it("shows figures without a toggle on landscape cards", async () => {
    taskResults.current = { "0-1": { status: "failed", figure_path: ["/fig/0-1.png"] } };
    const { container } = renderGrid();

    // The mocked layout gives 40px cells, below the old 50px figure threshold.
    expect(screen.queryByRole("tablist", { name: "Grid display" })).not.toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Result for QID 0-1" })).toBeInTheDocument();
    const figureCard = screen.getByRole("button", { name: "0-1: failed" });
    expect(figureCard).not.toHaveClass("bg-error");
    // No taller than half the 48px pitch, so it clears the perpendicular couplings.
    expect(figureCard.style.height).toBe("22px");
    expect(parseFloat(figureCard.style.width)).toBeGreaterThan(22);
    await expectNoA11yViolations(container);
  });

  it("shows a status dot for a result without a figure", async () => {
    taskResults.current = { "0-1": { status: "failed", figure_path: [] } };
    const { container } = renderGrid();

    expect(screen.queryByRole("img", { name: /Result for QID/ })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "0-1: failed" })).toHaveClass("bg-error");
    await expectNoA11yViolations(container);
  });
});

describe("CouplingGrid summaries", () => {
  it("shows the thumbnail of a summary and frees it on unmount", async () => {
    taskResults.current = { "0-1": { task_id: "t0", status: "completed", figure_count: 2 } };
    getTaskResultFigure.mockResolvedValue({ data: new Blob(["webp"]) });
    const revokeObjectURL = vi.fn();
    Object.assign(window.URL, { createObjectURL: () => "blob:t0", revokeObjectURL });

    const { container, unmount } = render(
      <CouplingGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckZX90"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    const image = await screen.findByRole("img", { name: "Result for QID 0-1" });
    expect(image).toHaveAttribute("src", "blob:t0");
    expect(getTaskResultFigure).toHaveBeenCalledExactlyOnceWith(
      "t0",
      0,
      { variant: "thumbnail" },
      expect.anything(),
      expect.any(AbortSignal),
    );
    await expectNoA11yViolations(container);

    unmount();
    expect(revokeObjectURL).toHaveBeenCalledExactlyOnceWith("blob:t0");
  });

  it("shows a status tile for a summary without a figure", () => {
    taskResults.current = { "0-1": { task_id: "t0", status: "completed", figure_count: 0 } };
    render(
      <CouplingGrid
        chipId="chip"
        topologyId="wide"
        selectedTask="CheckZX90"
        selectedDate="latest"
        gridSize={12}
      />,
    );

    expect(screen.getByRole("button", { name: "0-1: completed" })).toHaveClass("bg-success");
    expect(getTaskResultFigure).not.toHaveBeenCalled();
  });
});

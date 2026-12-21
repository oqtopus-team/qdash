import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  expectSrOnlyAnchoredToCanvas,
  installCanvasContextStub,
  lastCanvasFrame,
  squareChipTopology,
} from "@/test/chipCanvas";

import { OverviewQubitCanvas } from "../OverviewQubitCanvas";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

const SIZE = 12;
// With no measured width the canvas draws at maxCellSize (60px) with a 6px gap.
const PITCH = 66;
const center = (qid: number) => ({
  clientX: (qid % SIZE) * PITCH + 30,
  clientY: Math.floor(qid / SIZE) * PITCH + 30,
});

const FORUM_COLOR = "#123456";
const pinnedNote = {
  targetId: "0",
  content: "Drifting since the last cooldown",
  username: "alice",
  updatedAt: "2026-11-01T00:00:00Z",
};

// Every qubit but Q143 has a value.
const metricData = Object.fromEntries(
  Array.from({ length: SIZE * SIZE - 1 }, (_, qid) => [String(qid), { value: 10 + qid / 100 }]),
);

function renderCanvas(props: Partial<Parameters<typeof OverviewQubitCanvas>[0]> = {}) {
  return render(
    <OverviewQubitCanvas
      title="T1"
      metricData={metricData}
      unit="us"
      topologyId="square"
      colors={["#440154", "#fde724"]}
      metricKey="t1"
      {...props}
    />,
  );
}

const heatmap = () => screen.getByRole("application", { name: "T1 qubit heatmap" });
const frame = () => lastCanvasFrame("overview-chip-canvas");

let restoreCanvas: () => void;

beforeEach(() => {
  topology.current = squareChipTopology(SIZE);
  restoreCanvas = installCanvasContextStub();
});

afterEach(() => {
  cleanup();
  restoreCanvas();
});

describe("OverviewQubitCanvas", () => {
  it("draws all 144 qubits with QIDs and values and leaves the wheel to the page", () => {
    renderCanvas();

    const drawn = frame();
    expect(drawn.fills).toBeGreaterThanOrEqual(SIZE * SIZE);
    expect(drawn.texts).toContain("0");
    expect(drawn.texts).toContain("143");
    expect(drawn.texts).toContain("10.00");
    expect(drawn.texts).toContain("N/A");
    // The MUX labels show at this cell size.
    expect(drawn.texts).toContain("MUX0");

    // Not cancelled: the page scrolls over the heatmap.
    expect(fireEvent.wheel(heatmap(), { deltaY: 120 })).toBe(true);
  });

  it("draws note, cross-metric note, and forum markers", () => {
    const { rerender } = renderCanvas();
    const plain = frame().fills;

    rerender(
      <OverviewQubitCanvas
        title="T1"
        metricData={metricData}
        unit="us"
        topologyId="square"
        colors={["#440154", "#fde724"]}
        metricKey="t1"
        notedQids={new Set(["5"])}
        crossMetricNotedQids={new Set(["6"])}
        forumLinkedQids={{ "7": "bug" }}
        forumLabels={[{ id: "bug", label: "Bug", description: "", color: FORUM_COLOR }]}
      />,
    );

    const annotated = frame();
    expect(annotated.fills).toBe(plain + 3);
    expect(annotated.fillStyles).toContain(FORUM_COLOR);
  });

  it("shows the shared value-and-notes tooltip for the hovered qubit", () => {
    renderCanvas({
      targetNotedQids: new Set(["0"]),
      targetNotesByTarget: { "0": pinnedNote },
    });

    fireEvent.pointerMove(heatmap(), center(0));
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toContain("Q0: 10.0000 us");
    expect(tooltip.textContent).toContain("Drifting since the last cooldown");

    fireEvent.pointerMove(heatmap(), center(143));
    expect(screen.getByRole("tooltip").textContent).toContain("Q143: No data");

    fireEvent.pointerLeave(heatmap());
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("calls onQubitClick with the clicked qubit", () => {
    const onQubitClick = vi.fn();
    renderCanvas({ onQubitClick });

    fireEvent.click(heatmap(), center(13));
    expect(onQubitClick).toHaveBeenCalledWith("13");

    // The gap between cells is not a qubit.
    fireEvent.click(heatmap(), { clientX: 63, clientY: 30 });
    expect(onQubitClick).toHaveBeenCalledTimes(1);
  });

  it("moves the focus with the arrow keys and activates it with Enter and Space", () => {
    const onQubitClick = vi.fn();
    renderCanvas({ onQubitClick });

    const app = heatmap();
    fireEvent.focus(app);
    fireEvent.keyDown(app, { key: "ArrowRight" });
    expect(screen.getByRole("tooltip").textContent).toContain("Q0: 10.0000 us");

    fireEvent.keyDown(app, { key: "ArrowRight" });
    fireEvent.keyDown(app, { key: "ArrowDown" });
    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toContain("Q13: 10.1300 us");
    expect(app.getAttribute("aria-describedby")).toContain(tooltip.id);
    // The live region announces the focused qubit.
    expect(document.querySelector('[aria-live="polite"]')?.textContent).toBe("Q13: 10.1300 us");

    fireEvent.keyDown(app, { key: "Enter" });
    fireEvent.keyDown(app, { key: " " });
    expect(onQubitClick).toHaveBeenCalledTimes(2);
    expect(onQubitClick).toHaveBeenLastCalledWith("13");

    fireEvent.keyDown(app, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("opens the explorer, and activating a qubit there closes it before the callback", async () => {
    const onQubitClick = vi.fn();
    renderCanvas({ onQubitClick });

    const explore = screen.getByRole("button", { name: "Explore T1" });
    fireEvent.click(explore);
    const dialog = screen.getByRole("dialog", { name: "T1" });
    expect(within(dialog).getByTestId("chip-canvas")).toBeTruthy();
    expect(lastCanvasFrame().texts).toContain("143");

    canvasJumpTo("Jump to qubit or MUX", "Q20");
    expect(within(dialog).getByRole("region", { name: "Selected target" }).textContent).toContain(
      "Q20: 10.2000 us",
    );
    expect(onQubitClick).not.toHaveBeenCalled();

    fireEvent.click(within(dialog).getByRole("button", { name: "Inspect metric & notes" }));
    await waitFor(() => expect(onQubitClick).toHaveBeenCalledWith("20"));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(explore);
  });

  it("activates the selected explorer qubit with Enter", async () => {
    const onQubitClick = vi.fn();
    renderCanvas({ onQubitClick });

    fireEvent.click(screen.getByRole("button", { name: "Explore T1" }));
    canvasJumpTo("Jump to qubit or MUX", "7");
    fireEvent.keyDown(screen.getByRole("application", { name: "T1 explorer" }), {
      key: "Enter",
    });

    await waitFor(() => expect(onQubitClick).toHaveBeenCalledWith("7"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("reports No match in the explorer for a qubit the topology does not have", () => {
    topology.current = {
      ...squareChipTopology(2),
      qubits: { 0: { row: 0, col: 0 }, 1: { row: 0, col: 1 } },
    };
    renderCanvas({ metricData: { "0": { value: 1 }, "1": { value: 2 } } });

    fireEvent.click(screen.getByRole("button", { name: "Explore T1" }));
    canvasJumpTo("Jump to qubit or MUX", "Q999");
    expect(screen.getByRole("status").textContent).toBe("No match");
    expect(screen.getByRole("region", { name: "Selected target" }).textContent).not.toContain(
      "Q999",
    );

    canvasJumpTo("Jump to qubit or MUX", "Q1");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("draws the summary presentation with Q-prefixed labels", () => {
    renderCanvas({
      metricData: null,
      presentation: "summary",
      maxCellSize: 48,
      targetNotedQids: new Set(["3"]),
      title: undefined,
      onQubitClick: vi.fn(),
    });

    expect(screen.getByRole("application", { name: "Qubit summaries qubit heatmap" })).toBeTruthy();
    expect(lastCanvasFrame("overview-chip-canvas").texts).toContain("Q143");

    fireEvent.click(screen.getByRole("button", { name: "Explore Qubit summaries" }));
    canvasJumpTo("Jump to qubit or MUX", "Q3");
    expect(screen.getByRole("button", { name: "Edit pinned summary" })).toBeTruthy();
  });

  it("keeps its screen-reader text inside the positioned heatmap and explorer roots", () => {
    renderCanvas({ onQubitClick: vi.fn() });
    expectSrOnlyAnchoredToCanvas(heatmap());

    fireEvent.click(screen.getByRole("button", { name: "Explore T1" }));
    expectSrOnlyAnchoredToCanvas(screen.getByRole("application", { name: "T1 explorer" }));
  });

  it("has no detectable accessibility violations, closed and with the explorer open", async () => {
    const { container } = renderCanvas({ onQubitClick: vi.fn() });
    await expectNoA11yViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Explore T1" }));
    await expectNoA11yViolations(screen.getByRole("dialog"));
  });
});

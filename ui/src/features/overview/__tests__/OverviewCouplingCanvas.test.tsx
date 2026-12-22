import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import {
  canvasJumpTo,
  installCanvasContextStub,
  lastCanvasFrame,
  squareChipTopology,
} from "@/test/chipCanvas";

import { OverviewCouplingCanvas } from "../OverviewCouplingCanvas";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

const SIZE = 12;
// With no measured width the canvas draws at maxCellSize (60px) with a 6px gap.
const PITCH = 66;
/** Screen point of the badge between two neighboring qubits. */
const between = (a: number, b: number) => ({
  clientX: (((a % SIZE) + (b % SIZE)) / 2) * PITCH + 30,
  clientY: ((Math.floor(a / SIZE) + Math.floor(b / SIZE)) / 2) * PITCH + 30,
});

// Forward-direction values only, with 0-12 missing.
function couplingMetrics(couplings: [number, number][]) {
  return Object.fromEntries(
    couplings
      .filter(([a, b]) => !(a === 0 && b === 12))
      .map(([a, b]) => [`${a}-${b}`, { value: 0.9 + ((a + b) % 10) / 100 }]),
  );
}

let couplings: [number, number][] = [];

function renderCanvas(props: Partial<Parameters<typeof OverviewCouplingCanvas>[0]> = {}) {
  return render(
    <OverviewCouplingCanvas
      title="ZX90"
      metricData={couplingMetrics(couplings)}
      unit="%"
      topologyId="square"
      colors={["#440154", "#fde724"]}
      metricKey="zx90"
      {...props}
    />,
  );
}

const heatmap = () => screen.getByRole("application", { name: "ZX90 coupling heatmap" });
const frame = () => lastCanvasFrame("overview-chip-canvas");

let restoreCanvas: () => void;

beforeEach(() => {
  const chip = squareChipTopology(SIZE);
  couplings = chip.couplings;
  topology.current = chip;
  restoreCanvas = installCanvasContextStub();
});

afterEach(() => {
  cleanup();
  restoreCanvas();
});

describe("OverviewCouplingCanvas", () => {
  it("draws the 144-qubit backdrop and every coupling badge", () => {
    renderCanvas();
    expect(couplings).toHaveLength(264);

    const drawn = frame();
    expect(drawn.fills).toBeGreaterThanOrEqual(SIZE * SIZE + 264);
    expect(drawn.texts).toContain("143");
    expect(drawn.texts).toContain("0.91");
    expect(drawn.texts).toContain("—");
    expect(fireEvent.wheel(heatmap(), { deltaY: 120 })).toBe(true);
  });

  it("draws note and forum markers on the annotated couplings", () => {
    const { rerender } = renderCanvas();
    const plain = frame().fills;

    rerender(
      <OverviewCouplingCanvas
        title="ZX90"
        metricData={couplingMetrics(couplings)}
        unit="%"
        topologyId="square"
        colors={["#440154", "#fde724"]}
        metricKey="zx90"
        targetNotedTargets={new Set(["0-1"])}
        forumLinkedTargets={{ "1-2": "bug" }}
        forumLabels={[{ id: "bug", label: "Bug", description: "", color: "#abcdef" }]}
      />,
    );

    const annotated = frame();
    expect(annotated.fills).toBe(plain + 2);
    expect(annotated.fillStyles).toContain("#abcdef");
  });

  it("shows the coupling tooltip on hover and reports clicks by coupling ID", () => {
    const onCouplingClick = vi.fn();
    renderCanvas({ onCouplingClick });

    fireEvent.pointerMove(heatmap(), between(0, 1));
    expect(screen.getByRole("tooltip").textContent).toContain("Q0 → Q1: 0.9100 %");

    fireEvent.click(heatmap(), between(0, 12));
    expect(onCouplingClick).toHaveBeenCalledWith("0-12");
  });

  it("uses reversed coupling IDs in the reverse direction", () => {
    const onCouplingClick = vi.fn();
    renderCanvas({ onCouplingClick, reverseDirection: true });

    fireEvent.click(heatmap(), between(0, 1));
    expect(onCouplingClick).toHaveBeenCalledWith("1-0");
  });

  it("steps between couplings with the arrow keys and activates with Enter", () => {
    const onCouplingClick = vi.fn();
    renderCanvas({ onCouplingClick });

    const app = heatmap();
    fireEvent.focus(app);
    fireEvent.keyDown(app, { key: "ArrowRight" });
    expect(screen.getByRole("tooltip").textContent).toContain("Q0 → Q1");
    fireEvent.keyDown(app, { key: "ArrowRight" });
    expect(screen.getByRole("tooltip").textContent).toContain("Q1 → Q2");

    fireEvent.keyDown(app, { key: "Enter" });
    expect(onCouplingClick).toHaveBeenCalledWith("1-2");
  });

  it("jumps to a coupling in the explorer and activates it after closing", async () => {
    const onCouplingClick = vi.fn();
    renderCanvas({ onCouplingClick });

    fireEvent.click(screen.getByRole("button", { name: "Explore ZX90" }));
    const dialog = screen.getByRole("dialog", { name: "ZX90" });
    canvasJumpTo("Jump to coupling, qubit, or MUX", "Q13-Q14");
    expect(within(dialog).getByRole("region", { name: "Selected target" }).textContent).toContain(
      "Q13 → Q14: 0.9700 %",
    );

    fireEvent.keyDown(within(dialog).getByRole("application", { name: "ZX90 explorer" }), {
      key: "Enter",
    });
    await waitFor(() => expect(onCouplingClick).toHaveBeenCalledWith("13-14"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes the explorer without activating anything", async () => {
    const onCouplingClick = vi.fn();
    renderCanvas({ onCouplingClick });

    fireEvent.click(screen.getByRole("button", { name: "Explore ZX90" }));
    fireEvent.click(screen.getByRole("button", { name: "Close explorer" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(onCouplingClick).not.toHaveBeenCalled();
  });

  it("keeps one badge per qubit pair when the data holds both directions", async () => {
    // No topology couplings: the canvas falls back to the coupling IDs in the data.
    topology.current = { ...squareChipTopology(SIZE), couplings: [] };
    const metricData = { "0-1": { value: 0.91 }, "1-0": { value: 0.82 } };
    const onCouplingClick = vi.fn();
    const { rerender } = renderCanvas({ metricData, onCouplingClick });

    let texts = frame().texts;
    expect(texts).toContain("0.91");
    expect(texts).not.toContain("0.82");
    fireEvent.pointerMove(heatmap(), between(0, 1));
    expect(screen.getByRole("tooltip").textContent).toContain("Q0 → Q1: 0.9100 %");
    fireEvent.click(heatmap(), between(0, 1));
    expect(onCouplingClick).toHaveBeenLastCalledWith("0-1");

    fireEvent.click(screen.getByRole("button", { name: "Explore ZX90" }));
    canvasJumpTo("Jump to coupling, qubit, or MUX", "1-0");
    expect(screen.getByRole("region", { name: "Selected target" }).textContent).toContain(
      "Q0 → Q1: 0.9100 %",
    );
    fireEvent.click(screen.getByRole("button", { name: "Close explorer" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

    rerender(
      <OverviewCouplingCanvas
        title="ZX90"
        metricData={metricData}
        unit="%"
        topologyId="square"
        colors={["#440154", "#fde724"]}
        metricKey="zx90"
        reverseDirection
        onCouplingClick={onCouplingClick}
      />,
    );
    texts = frame().texts;
    expect(texts).toContain("0.82");
    expect(texts).not.toContain("0.91");
    fireEvent.click(heatmap(), between(0, 1));
    expect(onCouplingClick).toHaveBeenLastCalledWith("1-0");
  });

  it("keeps the data's direction when only the reverse ID is reported", () => {
    topology.current = { ...squareChipTopology(SIZE), couplings: [] };
    const onCouplingClick = vi.fn();
    renderCanvas({ metricData: { "1-0": { value: 0.82 } }, onCouplingClick });

    expect(frame().texts).toContain("0.82");
    fireEvent.pointerMove(heatmap(), between(0, 1));
    expect(screen.getByRole("tooltip").textContent).toContain("Q1 → Q0: 0.8200 %");
    fireEvent.click(heatmap(), between(0, 1));
    expect(onCouplingClick).toHaveBeenCalledWith("1-0");
  });

  it("reports No match in the explorer for a qubit the topology does not have", () => {
    renderCanvas();
    fireEvent.click(screen.getByRole("button", { name: "Explore ZX90" }));

    canvasJumpTo("Jump to coupling, qubit, or MUX", "Q999");
    expect(screen.getByRole("status").textContent).toBe("No match");
  });

  it("has no detectable accessibility violations, closed and with the explorer open", async () => {
    const { container } = renderCanvas({
      onCouplingClick: vi.fn(),
      presentation: "summary",
      maxCellSize: 48,
    });
    await expectNoA11yViolations(container);

    fireEvent.click(screen.getByRole("button", { name: "Explore ZX90" }));
    await expectNoA11yViolations(screen.getByRole("dialog"));
  });
});

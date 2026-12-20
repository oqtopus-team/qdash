import { cleanup, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { buildMuxGroupBoxes, buildQidToMux } from "@/lib/utils/mux-groups";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

import { QubitMetricsCanvas } from "../QubitMetricsCanvas";

const topology = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => topology.current,
}));

vi.mock("../QubitMetricHistoryModal", () => ({
  QubitMetricHistoryModal: ({ qid }: { qid: string }) => <p>History of {qid}</p>,
}));

/** A square chip with 2x2 MUXes, numbered row-major. */
function squareTopology(size: number) {
  const qubits: Record<number, { row: number; col: number }> = {};
  for (let qid = 0; qid < size * size; qid++) {
    qubits[qid] = { row: Math.floor(qid / size), col: qid % size };
  }
  const muxes: Record<string, number[]> = {};
  for (let qid = 0; qid < size * size; qid++) {
    const { row, col } = qubits[qid];
    const mux = Math.floor(row / 2) * (size / 2) + Math.floor(col / 2);
    (muxes[mux] ??= []).push(qid);
  }
  const muxGroups = buildMuxGroupBoxes(muxes, qubits);
  return {
    muxSize: 2,
    hasMux: true,
    layoutType: "grid",
    showMuxBoundaries: true,
    qubits,
    gridSize: size,
    muxGroups,
    qidToMux: buildQidToMux(muxGroups),
  };
}

function metricsFor(count: number) {
  return Object.fromEntries(
    Array.from({ length: count }, (_, qid) => [
      String(qid),
      { value: qid === 5 ? null : 20 + (qid % 50), stddev: 0.5 },
    ]),
  );
}

interface Frame {
  fills: number;
  texts: string[];
}

// Each canvas gets a recording 2D context: a frame starts at clearRect and counts the tile
// fills and the text drawn into it.
const framesByCanvas = new WeakMap<HTMLCanvasElement, Frame[]>();
const originalGetContext = Object.getOwnPropertyDescriptor(
  HTMLCanvasElement.prototype,
  "getContext",
);

function createContextStub(frames: Frame[]) {
  const current = () => frames[frames.length - 1] ?? { fills: 0, texts: [] };
  const recorded: Record<string | symbol, unknown> = {
    clearRect: () => frames.push({ fills: 0, texts: [] }),
    fill: () => {
      current().fills += 1;
    },
    fillText: (text: string) => {
      current().texts.push(text);
    },
    measureText: (text: string) => ({ width: text.length * 6 }),
  };
  return new Proxy(recorded, {
    get(target, prop) {
      if (!(prop in target)) target[prop] = vi.fn();
      return target[prop];
    },
    set(target, prop, value) {
      target[prop] = value;
      return true;
    },
  });
}

function lastFrame(): Frame {
  const frames = framesByCanvas.get(screen.getByTestId("chip-canvas")) ?? [];
  const frame = frames[frames.length - 1];
  expect(frame).toBeDefined();
  return frame;
}

const baseProps = {
  title: "T1",
  metricKey: "t1",
  unit: "us",
  colorScale: { min: 0, max: 0, colors: ["#440154", "#fde724"] },
  chipId: "chip-1",
  topologyId: "square",
  selectedDate: "latest",
};

function renderCanvas(size: number) {
  topology.current = squareTopology(size);
  return renderWithRouter(
    <QubitMetricsCanvas {...baseProps} metricData={metricsFor(size * size)} gridSize={size} />,
  );
}

function jumpTo(query: string) {
  const input = screen.getByRole("searchbox", { name: "Jump to qubit or MUX" });
  fireEvent.change(input, { target: { value: query } });
  fireEvent.submit(input.closest("form")!);
}

const inspector = () => screen.queryByRole("complementary", { name: /inspector/ });

beforeEach(() => {
  Object.defineProperty(HTMLCanvasElement.prototype, "getContext", {
    configurable: true,
    value: function getContext(this: HTMLCanvasElement) {
      let frames = framesByCanvas.get(this);
      if (!frames) {
        frames = [];
        framesByCanvas.set(this, frames);
      }
      return createContextStub(frames);
    },
  });
});

afterEach(() => {
  cleanup();
  if (originalGetContext) {
    Object.defineProperty(HTMLCanvasElement.prototype, "getContext", originalGetContext);
  }
});

describe("QubitMetricsCanvas", () => {
  it("draws a 144-qubit chip at the compact level with QIDs and values", () => {
    renderCanvas(12);

    const frame = lastFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(144);
    expect(frame.texts).toContain("143");
    expect(frame.texts).toContain("N/A");
    expect(frame.texts).not.toContain("(us)");
    expect(inspector()).toBeNull();
  });

  it("draws a 1024-qubit chip as an overview without text", () => {
    renderCanvas(32);

    const frame = lastFrame();
    expect(frame.fills).toBeGreaterThanOrEqual(1024);
    expect(frame.texts).toEqual([]);
    expect(screen.getByTestId("chip-canvas-minimap")).toBeInTheDocument();
  });

  it("jumps to a searched qubit, zooms in to detail, and inspects it", () => {
    renderCanvas(32);

    jumpTo("Q143");

    const panel = inspector();
    expect(panel).toHaveAccessibleName("Qubit 143 inspector");
    expect(within(panel!).getByText("Q143")).toBeInTheDocument();
    expect(within(panel!).getByText("MUX 39")).toBeInTheDocument();
    expect(within(panel!).getByTestId("inspector-value")).toHaveTextContent("63.0000 ± 0.5000 us");
    expect(within(panel!).getByRole("link", { name: "Details" })).toHaveAttribute(
      "href",
      "/chip/chip-1/qubit/143",
    );
    // Zoomed far enough for the detail level: units and stddev are drawn.
    expect(lastFrame().texts).toContain("(us)");
    expect(lastFrame().texts).toContain("± 0.50");
  });

  it("accepts a bare number, reports no match, and frames a MUX without selecting", () => {
    renderCanvas(12);

    jumpTo("999");
    expect(screen.getByRole("status")).toHaveTextContent("No match");
    expect(inspector()).toBeNull();

    jumpTo("MUX 3");
    expect(screen.queryByText("No match")).toBeNull();
    expect(inspector()).toBeNull();

    jumpTo("5");
    expect(inspector()).toHaveAccessibleName("Qubit 5 inspector");
    expect(within(inspector()!).getByTestId("inspector-value")).toHaveTextContent("No data");
  });

  it("steps the inspected qubit with the arrow keys and clears it with Escape", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });

    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 0 inspector");

    jumpTo("Q12");
    fireEvent.keyDown(canvas, { key: "ArrowRight" });
    expect(inspector()).toHaveAccessibleName("Qubit 13 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowDown" });
    expect(inspector()).toHaveAccessibleName("Qubit 25 inspector");
    fireEvent.keyDown(canvas, { key: "ArrowUp" });
    fireEvent.keyDown(canvas, { key: "ArrowLeft" });
    expect(inspector()).toHaveAccessibleName("Qubit 12 inspector");

    fireEvent.keyDown(canvas, { key: "Escape" });
    expect(inspector()).toBeNull();
  });

  it("zooms with the toolbar and keys, and fits again with 0", () => {
    renderCanvas(12);
    const canvas = screen.getByRole("application", { name: "T1 chip canvas" });
    const zoomReadout = () => screen.getByRole("group", { name: "Zoom" }).textContent;
    const fitted = zoomReadout();

    fireEvent.click(screen.getByRole("button", { name: "Zoom in" }));
    fireEvent.keyDown(canvas, { key: "+" });
    expect(zoomReadout()).not.toBe(fitted);

    fireEvent.keyDown(canvas, { key: "0" });
    expect(zoomReadout()).toBe(fitted);
  });

  it("opens the qubit history from the inspector", () => {
    renderCanvas(12);
    jumpTo("Q7");

    fireEvent.click(screen.getByRole("button", { name: "History" }));

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("7 - T1");
    expect(within(dialog).getByText("History of 7")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "Close history" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(inspector()).toHaveAccessibleName("Qubit 7 inspector");
  });

  it("has no accessibility violations with the inspector open", async () => {
    renderCanvas(12);
    jumpTo("Q3");
    expect(inspector()).not.toBeNull();

    await expectNoA11yViolations();
  });
});

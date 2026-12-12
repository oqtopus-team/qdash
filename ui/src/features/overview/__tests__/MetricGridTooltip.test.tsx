import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { CouplingMetricGrid } from "../CouplingMetricGrid";
import { QubitMetricGrid } from "../QubitMetricGrid";

vi.mock("@/hooks/useTopologyConfig", () => ({
  useTopologyConfig: () => ({
    muxSize: 2,
    hasMux: false,
    layoutType: "grid",
    qubits: { 0: { row: 0, col: 0 }, 1: { row: 0, col: 1 } },
    couplings: [[0, 1]],
    gridSize: 2,
  }),
}));

const pinnedNote = {
  targetId: "0",
  content: "Drifting since the last cooldown",
  username: "alice",
  updatedAt: "2026-11-01T00:00:00Z",
};

describe("metric grid tooltips", () => {
  afterEach(cleanup);

  it("shows the qubit value and pinned summary when a cell receives keyboard focus", () => {
    render(
      <QubitMetricGrid
        metricData={{ "0": { value: 12.3456 } }}
        unit="us"
        topologyId="square"
        colors={["#000000", "#ffffff"]}
        targetNotedQids={new Set(["0"])}
        targetNotesByTarget={{ "0": pinnedNote }}
        metricKey="t1"
        onQubitClick={vi.fn()}
      />,
    );

    const cell = screen.getByRole("button", { name: /^0: 12\.3456 us/ });
    fireEvent.focus(cell);

    const tooltip = screen.getByRole("tooltip");
    expect(tooltip.textContent).toContain("Q0: 12.3456 us");
    expect(tooltip.textContent).toContain("Drifting since the last cooldown");
    expect(cell.getAttribute("aria-describedby")).toBe(tooltip.id);

    fireEvent.keyDown(cell, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("shows only the value header for a coupling without notes", () => {
    render(
      <CouplingMetricGrid
        metricData={{ "0-1": { value: 0.9912 } }}
        unit="%"
        topologyId="square"
        colors={["#000000", "#ffffff"]}
        metricKey="cz_fidelity"
        onCouplingClick={vi.fn()}
      />,
    );

    fireEvent.focus(screen.getByRole("button", { name: /^Q0→Q1: 0\.9912 %/ }));

    expect(screen.getByRole("tooltip").textContent).toBe("Q0 → Q1: 0.9912 %");
  });

  function renderQubitGrid() {
    return render(
      <QubitMetricGrid
        metricData={{ "0": { value: 12.3456 }, "1": { value: 7.5 } }}
        unit="us"
        topologyId="square"
        colors={["#000000", "#ffffff"]}
        targetNotedQids={new Set(["0"])}
        targetNotesByTarget={{ "0": pinnedNote }}
        metricKey="t1"
        onQubitClick={vi.fn()}
      />,
    );
  }

  it("mounts no tooltip until a cell is hovered, then one after the hover delay", () => {
    vi.useFakeTimers();
    try {
      renderQubitGrid();
      expect(screen.queryByRole("tooltip")).toBeNull();

      const cell = screen.getByRole("button", { name: /^0: 12\.3456 us/ });
      fireEvent.pointerOver(cell);
      expect(screen.queryByRole("tooltip")).toBeNull();

      act(() => {
        vi.advanceTimersByTime(350);
      });
      expect(screen.getAllByRole("tooltip")).toHaveLength(1);
      expect(screen.getByRole("tooltip").textContent).toContain("Q0: 12.3456 us");

      // Moving to the neighbour switches the one tooltip at once.
      const neighbour = screen.getByRole("button", { name: /^1: 7\.5000 us/ });
      fireEvent.pointerOut(cell, { relatedTarget: neighbour });
      fireEvent.pointerOver(neighbour, { relatedTarget: cell });
      const tooltips = screen.getAllByRole("tooltip");
      expect(tooltips).toHaveLength(1);
      expect(tooltips[0].textContent).toBe("Q1: 7.5000 us");
      expect(neighbour.getAttribute("aria-describedby")).toBe(tooltips[0].id);
      expect(cell.hasAttribute("aria-describedby")).toBe(false);

      fireEvent.pointerOut(neighbour);
      expect(screen.queryByRole("tooltip")).toBeNull();
      expect(neighbour.hasAttribute("aria-describedby")).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("closes on an ancestor or window scroll and drops a pending hover open", () => {
    vi.useFakeTimers();
    try {
      render(
        <div data-testid="scroller">
          <QubitMetricGrid
            metricData={{ "0": { value: 12.3456 }, "1": { value: 7.5 } }}
            unit="us"
            topologyId="square"
            colors={["#000000", "#ffffff"]}
            metricKey="t1"
            onQubitClick={vi.fn()}
          />
        </div>,
      );
      const cell = screen.getByRole("button", { name: /^0: 12\.3456 us/ });

      // A scroll of the grid's container closes the open tooltip.
      fireEvent.pointerOver(cell);
      act(() => {
        vi.advanceTimersByTime(350);
      });
      expect(screen.getByRole("tooltip")).toBeInTheDocument();
      fireEvent.scroll(screen.getByTestId("scroller"));
      expect(screen.queryByRole("tooltip")).toBeNull();

      // A window scroll while the hover delay runs cancels the open.
      fireEvent.pointerOut(cell);
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      fireEvent.pointerOver(cell);
      fireEvent.scroll(window);
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(screen.queryByRole("tooltip")).toBeNull();
      expect(cell.hasAttribute("aria-describedby")).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps focus on the cell and closes when focus leaves it", () => {
    renderQubitGrid();
    const cell = screen.getByRole("button", { name: /^0: 12\.3456 us/ });
    act(() => cell.focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    expect(document.activeElement).toBe(cell);

    act(() => cell.blur());
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  it("has no accessibility violations with the shared tooltip open", async () => {
    renderQubitGrid();
    act(() => screen.getByRole("button", { name: /^0: 12\.3456 us/ }).focus());
    expect(screen.getByRole("tooltip")).toBeInTheDocument();

    await expectNoA11yViolations();
  });
});

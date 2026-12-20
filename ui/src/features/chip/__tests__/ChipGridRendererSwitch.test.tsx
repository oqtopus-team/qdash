import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { CHIP_GRID_RENDERER_STORAGE_KEY } from "@/hooks/useChipGridRenderer";

import { ChipGridRendererSwitch } from "../ChipGridRendererSwitch";

vi.mock("../QubitGrid", () => ({ QubitGrid: () => <p>qubit grid</p> }));
vi.mock("../QubitTaskCanvas", () => ({ QubitTaskCanvas: () => <p>qubit canvas</p> }));
vi.mock("../CouplingGrid", () => ({ CouplingGrid: () => <p>coupling grid</p> }));
vi.mock("../CouplingTaskCanvas", () => ({ CouplingTaskCanvas: () => <p>coupling canvas</p> }));

const props = {
  chipId: "chip-1",
  topologyId: "square",
  selectedTask: "CheckRabi",
  selectedDate: "latest",
  gridSize: 12,
};

afterEach(() => {
  cleanup();
  localStorage.clear();
});

describe("ChipGridRendererSwitch", () => {
  it("defaults to the grids and applies one choice to qubit and coupling views", async () => {
    const { rerender } = render(<ChipGridRendererSwitch target="1q" {...props} />);
    expect(screen.getByText("qubit grid")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Grid" })).toHaveAttribute("aria-selected", "true");
    await expectNoA11yViolations();

    fireEvent.click(screen.getByRole("tab", { name: "Canvas (Beta)" }));
    expect(screen.getByText("qubit canvas")).toBeInTheDocument();
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("canvas");
    await expectNoA11yViolations();

    rerender(<ChipGridRendererSwitch target="2q" {...props} />);
    expect(screen.getByText("coupling canvas")).toBeInTheDocument();
    expect(screen.getByRole("tablist", { name: "Coupling chip renderer" })).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "Grid" }));
    expect(screen.getByText("coupling grid")).toBeInTheDocument();
    expect(localStorage.getItem(CHIP_GRID_RENDERER_STORAGE_KEY)).toBe("grid");
  });

  it("keeps two mounted switches in step", () => {
    render(
      <>
        <ChipGridRendererSwitch target="1q" {...props} />
        <ChipGridRendererSwitch target="2q" {...props} />
      </>,
    );
    fireEvent.click(screen.getAllByRole("tab", { name: "Canvas (Beta)" })[0]);
    expect(screen.getByText("qubit canvas")).toBeInTheDocument();
    expect(screen.getByText("coupling canvas")).toBeInTheDocument();
  });
});

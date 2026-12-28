import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import { installCanvasContextStub } from "@/test/chipCanvas";

import { ChipCanvasViewport } from "../ChipCanvasViewport";

let restoreCanvas: () => void;

beforeEach(() => {
  restoreCanvas = installCanvasContextStub();
});

afterEach(() => {
  cleanup();
  restoreCanvas();
});

function renderViewport() {
  render(
    <ChipCanvasViewport
      rows={2}
      cols={2}
      ariaLabel="Test canvas"
      draw={vi.fn()}
      items={[]}
      selectedId={null}
      onSelectedIdChange={vi.fn()}
      aside={
        <aside aria-label="Inspector">
          <button type="button">Details</button>
        </aside>
      }
    />,
  );
  return {
    canvas: screen.getByRole("application", { name: "Test canvas" }),
    panel: screen.getByRole("complementary", { name: "Inspector" }).parentElement!,
  };
}

// happy-dom does no layout, so these check the classes that make the narrow layout scroll.
describe("ChipCanvasViewport fullscreen", () => {
  it("scrolls the panel below the canvas on narrow screens", async () => {
    const { canvas, panel } = renderViewport();
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));

    expect(panel).toHaveClass("max-lg:max-h-1/2", "max-lg:overflow-y-auto");
    // A fixed minimum height would push the panel off a short screen.
    expect(canvas).toHaveClass("min-h-0");
    expect(canvas).not.toHaveClass("min-h-[360px]");
    await expectNoA11yViolations();
  });

  it("leaves the panel to the page's own scrolling outside fullscreen", () => {
    const { canvas, panel } = renderViewport();
    fireEvent.click(screen.getByRole("button", { name: "Fullscreen" }));
    fireEvent.click(screen.getByRole("button", { name: "Exit fullscreen" }));

    expect(panel).not.toHaveClass("max-lg:overflow-y-auto");
    expect(canvas).toHaveClass("min-h-[360px]");
  });
});

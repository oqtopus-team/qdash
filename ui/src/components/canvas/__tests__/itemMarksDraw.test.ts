import { describe, expect, it, vi } from "vite-plus/test";

import type { ChipCanvasFrame } from "../ChipCanvasViewport";
import { type CanvasItemMark, drawItemMarks, itemMarkFill } from "../itemMarksDraw";
import type { CanvasThemeColors } from "../useCanvasThemeColors";

const colors = { error: "red", info: "blue", neutral: "gray" } as CanvasThemeColors;

function createFrame(lod: ChipCanvasFrame["lod"] = "detail") {
  const names = "beginPath moveTo lineTo arcTo closePath fill stroke setLineDash fillText";
  const methods = Object.fromEntries(names.split(" ").map((name) => [name, vi.fn()]));
  const frame: ChipCanvasFrame = {
    ctx: methods as never as CanvasRenderingContext2D,
    transform: { scale: 1, offsetX: 0, offsetY: 0 },
    viewport: { width: 330, height: 100 },
    visible: null,
    lod,
    cellPx: 100,
    colors,
    cellOrigin: (row, col) => ({ x: col * 110, y: row * 110 }),
  };
  return { frame, ctx: methods };
}

const items = ["a", "b", "c", "offscreen"].map((id, index) => ({
  id,
  row: 0,
  col: id === "offscreen" ? 100 : index,
  halfWidth: 0.5,
  halfHeight: 0.5,
}));

const marksOf = (marks: Record<string, CanvasItemMark>) => (id: string) => marks[id];

describe("drawItemMarks", () => {
  it("covers an excluded item with a dashed, hatched tile", () => {
    const { frame, ctx } = createFrame();
    drawItemMarks(frame, items, marksOf({ a: "excluded" }));

    expect(ctx.setLineDash.mock.calls.map(([dash]) => dash.length > 0)).toEqual([true, false]);
    expect(ctx.fill).toHaveBeenCalledOnce();
    expect(ctx.stroke).toHaveBeenCalledTimes(2);
    expect(ctx.fillText.mock.calls.map(([text]) => text)).toEqual(["a"]);
  });

  it("only outlines a failed item, so its result stays visible", () => {
    const { frame, ctx } = createFrame();
    drawItemMarks(frame, items, marksOf({ b: "failed" }));

    expect(ctx.fill).not.toHaveBeenCalled();
    expect(ctx.fillText).not.toHaveBeenCalled();
    expect(ctx.stroke).toHaveBeenCalledOnce();
  });

  it("skips unmarked and off-screen items, and labels in the overview", () => {
    const { frame, ctx } = createFrame("overview");
    drawItemMarks(frame, items, marksOf({ c: "awaiting", offscreen: "awaiting" }));

    expect(ctx.fill).toHaveBeenCalledOnce();
    expect(ctx.fillText).not.toHaveBeenCalled();
  });
});

describe("itemMarkFill", () => {
  it("tells the marks apart on the minimap", () => {
    const fills = (["excluded", "awaiting", "failed"] as const).map((mark) =>
      itemMarkFill(mark, colors),
    );
    expect(fills).toEqual(["gray", "blue", "red"]);
  });
});

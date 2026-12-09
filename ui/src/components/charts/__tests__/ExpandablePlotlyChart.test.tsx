import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ExpandablePlotlyChart } from "@/components/charts/ExpandablePlotlyChart";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { expectNoA11yViolations } from "@/test/a11y";

// Render the code-split Plot as a probe exposing the layout it receives.
vi.mock("@/components/charts/Plot", () => ({
  default: function PlotProbe({ layout }: { layout: { height?: number } }) {
    return <div data-testid="plot" data-height={layout.height ?? "auto"} />;
  },
}));

afterEach(cleanup);

function renderChart(layout: Record<string, unknown> = {}) {
  return render(
    <TooltipProvider>
      <ExpandablePlotlyChart data={[{ y: [1, 2] }]} layout={layout} />
    </TooltipProvider>,
  );
}

describe("ExpandablePlotlyChart", () => {
  it("renders a fixed-height inline chart", async () => {
    renderChart();
    expect((await screen.findByTestId("plot")).dataset.height).toBe("300");
    await expectNoA11yViolations();
  });

  it("opens the chart in a dialog titled after the layout, and closes it", async () => {
    renderChart({ title: { text: "T1 decay" } });

    fireEvent.click(screen.getByRole("button", { name: "Expand chart" }));
    const dialog = screen.getByRole("dialog", { name: "T1 decay" });
    expect(dialog).toBeInTheDocument();
    await waitFor(() => expect(screen.getAllByTestId("plot")).toHaveLength(2));
    expect(screen.getAllByTestId("plot").map((plot) => plot.dataset.height)).toEqual([
      "300",
      "auto",
    ]);
    await expectNoA11yViolations(dialog);

    fireEvent.click(screen.getByRole("button", { name: "Close expanded chart" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("names the dialog Chart when the layout has no title", () => {
    renderChart();
    fireEvent.click(screen.getByRole("button", { name: "Expand chart" }));
    expect(screen.getByRole("dialog", { name: "Chart" })).toBeInTheDocument();
  });
});

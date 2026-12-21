import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { MetricsStatsCards } from "@/features/metrics/MetricsStatsCards";

describe("MetricsStatsCards", () => {
  afterEach(() => cleanup());

  it("distinguishes unavailable statistics from measured zero values", () => {
    render(
      <MetricsStatsCards
        metricData={{ "0": { value: null }, "1": { value: null } }}
        title="T1"
        unit="us"
        gridSize={2}
        metricType="qubit"
      />,
    );

    expect(screen.getAllByLabelText("No data")).toHaveLength(4);
    expect(screen.queryByText("0")).toBeNull();
  });

  it("calculates the median across an even number of values", () => {
    render(
      <MetricsStatsCards
        metricData={{ "0": { value: 1 }, "1": { value: 3 } }}
        title="T1"
        unit="us"
        gridSize={2}
        metricType="qubit"
      />,
    );

    expect(screen.getByText("Median T1").parentElement?.textContent).toContain("2");
  });

  it("shows final values on first render with a neutral maximum", () => {
    render(
      <MetricsStatsCards
        metricData={{ "0": { value: 12.345 }, "1": { value: 0.0123 }, "2": { value: 2500 } }}
        title="T1"
        unit="us"
        gridSize={2}
        metricType="qubit"
      />,
    );

    const valueOf = (title: string) =>
      screen.getByText(title).parentElement?.querySelector(".stat-value");
    const textOf = (title: string) => valueOf(title)?.querySelector(".sr-only")?.textContent;

    expect(textOf("Minimum")).toBe("0.012");
    expect(textOf("Median T1")).toBe("12.35");
    expect(textOf("Maximum")).toBe("2,500");
    expect(valueOf("Maximum")?.className).not.toContain("text-success");
  });

  it("rolls statistic digits visually while screen readers get one plain value", () => {
    const { container, rerender } = render(
      <MetricsStatsCards
        metricData={{ "0": { value: 1.5 } }}
        title="T1"
        unit="us"
        gridSize={2}
        metricType="qubit"
      />,
    );

    const flows = container.querySelectorAll("number-flow-react");
    expect(flows).toHaveLength(4);
    flows.forEach((flow) => expect(flow.closest("[aria-hidden='true']")).not.toBeNull());
    expect(container.querySelectorAll(".sr-only")).toHaveLength(4);
    container
      .querySelectorAll(".sr-only")
      .forEach((label) => expect(label).toHaveTextContent("1.50"));

    rerender(
      <MetricsStatsCards
        metricData={{ "0": { value: 1.5 }, "1": { value: 2.5 } }}
        title="T1"
        unit="us"
        gridSize={2}
        metricType="qubit"
      />,
    );
    expect(
      screen.getByText("Average T1").parentElement?.querySelector(".sr-only"),
    ).toHaveTextContent("2.00");
  });
});

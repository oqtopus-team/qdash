import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { chartTheme } from "@/lib/chartTheme";
import { expectNoA11yViolations } from "@/test/a11y";

import { MetricsCdfChart } from "../MetricsCdfChart";

const values = (...items: (number | null)[]) =>
  Object.fromEntries(items.map((value, index) => [`Q${index}`, { value }]));

const swatchOf = (text: string) => screen.getByText(text).previousElementSibling;

afterEach(cleanup);

describe("MetricsCdfChart", () => {
  it("shows one metric with its count and median", async () => {
    render(<MetricsCdfChart metricData={values(10, 20, 30, null)} title="T1" unit="μs" />);

    expect(screen.getByRole("button", { name: "CDF - T1" })).toBeInTheDocument();
    expect(screen.getByText("T1 (n=3)")).toBeInTheDocument();
    expect(screen.getByText("Median: 20.00")).toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it("shows grouped metrics and keeps their colors when one is empty", async () => {
    render(
      <MetricsCdfChart
        metricsData={[
          { key: "t1", title: "T1", data: values(10, 20) },
          { key: "t2_star", title: "T2*", data: values(null) },
          { key: "t2_echo", title: "T2 echo", data: values(0, 5) },
        ]}
        groupTitle="Coherence times"
        unit="μs"
      />,
    );

    expect(screen.getByRole("button", { name: "CDF - Coherence times" })).toBeInTheDocument();
    expect(screen.getByText("T1 Median: 20.00")).toBeInTheDocument();
    expect(screen.getByText("T2 echo Median: 5.00")).toBeInTheDocument();
    expect(screen.queryByText(/^T2\*/)).not.toBeInTheDocument();
    const { series } = chartTheme(false);
    expect(swatchOf("T1 (n=2)")).toHaveStyle({ borderColor: series[0] });
    expect(swatchOf("T2 echo (n=2)")).toHaveStyle({ borderColor: series[2] });
    await expectNoA11yViolations();
  });

  it.each([
    { name: "one metric", props: { metricData: values(null), title: "T1", unit: "μs" } },
    { name: "a group", props: { metricsData: [], groupTitle: "Coherence", unit: "μs" } },
  ])("shows an empty state when $name has no values", ({ props }) => {
    render(<MetricsCdfChart {...props} />);

    expect(screen.getByText("No data available")).toBeInTheDocument();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("hides and isolates a metric from the legend", async () => {
    render(
      <MetricsCdfChart
        metricsData={[
          { key: "t1", title: "T1", data: values(10, 20) },
          { key: "t2_echo", title: "T2 echo", data: values(5, 15) },
        ]}
        groupTitle="Coherence times"
        unit="μs"
      />,
    );
    const t1 = screen.getByRole("button", { name: /^T1 \(n=2\)/ });
    const t2 = screen.getByRole("button", { name: /^T2 echo \(n=2\)/ });

    fireEvent.click(t1);
    expect(t1).toHaveAttribute("aria-pressed", "false");
    expect(t2).toHaveAttribute("aria-pressed", "true");

    fireEvent.doubleClick(t1);
    expect(t1).toHaveAttribute("aria-pressed", "true");
    expect(t2).toHaveAttribute("aria-pressed", "false");
    await expectNoA11yViolations();
  });

  it("collapses and reopens the chart", async () => {
    render(<MetricsCdfChart metricData={values(10, 20)} title="T1" unit="μs" />);
    const header = screen.getByRole("button", { name: "CDF - T1" });
    expect(header).toHaveAttribute("aria-expanded", "true");

    fireEvent.click(header);
    expect(header).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("img")).not.toBeInTheDocument();

    fireEvent.click(header);
    expect(screen.getByRole("img", { name: /^CDF chart\. T1/ })).toBeInTheDocument();
  });

  it("toggles between compact and full width", () => {
    const { container } = render(
      <MetricsCdfChart metricData={values(10, 20)} title="T1" unit="μs" />,
    );
    expect(container.firstChild).toHaveClass("max-w-xl");

    fireEvent.click(screen.getByRole("button", { name: "Expand" }));
    expect(container.firstChild).not.toHaveClass("max-w-xl");

    fireEvent.click(screen.getByRole("button", { name: "Compact" }));
    expect(container.firstChild).toHaveClass("max-w-xl");
  });
});

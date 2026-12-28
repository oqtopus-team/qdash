import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { OverviewCdfChart } from "../OverviewCdfChart";

afterEach(cleanup);

describe("OverviewCdfChart", () => {
  it("shows the metric, its count of measured values, and no legend", async () => {
    const data = { Q00: { value: 0 }, Q01: { value: 40 }, Q02: { value: null } };
    render(<OverviewCdfChart metricData={data} title="T1" unit="μs" height={260} />);

    expect(screen.getByText(/^CDF · T1/)).toHaveTextContent("CDF · T1 (n=2)");
    expect(
      screen.getByRole("img", { name: "CDF chart. T1: n=2, median 40.00 μs" }).parentElement,
    ).toHaveStyle({ height: "260px" });
    expect(screen.queryByText(/^Median/)).not.toBeInTheDocument();
    await expectNoA11yViolations();
  });

  it.each([
    { name: "missing data", metricData: null },
    { name: "only null values", metricData: { Q00: { value: null } } },
  ])("shows an empty state for $name", ({ metricData }) => {
    render(<OverviewCdfChart metricData={metricData} title="T1" unit="μs" />);

    expect(screen.getByText("No CDF data")).toBeInTheDocument();
    expect(screen.queryByRole("img")).not.toBeInTheDocument();
  });
});

import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { UnitMismatchNotice } from "@/components/features/analysis/TimeSeriesView/UnitMismatchNotice";

describe("UnitMismatchNotice", () => {
  it("announces a partial exclusion with a semantic warning color", () => {
    render(<UnitMismatchNotice message="1 of 3 points hidden from the chart" />);

    const notice = screen.getByRole("status");
    expect(notice).toHaveTextContent("1 of 3 points hidden from the chart");
    expect(notice).toHaveClass("text-warning");
  });

  it("renders nothing without a message", () => {
    const { container } = render(<UnitMismatchNotice message={null} />);

    expect(container).toBeEmptyDOMElement();
  });
});

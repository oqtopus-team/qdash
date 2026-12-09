import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { EnvironmentBadge } from "@/components/ui/EnvironmentBadge";

describe("EnvironmentBadge", () => {
  afterEach(cleanup);

  it("shows the environment name", () => {
    render(<EnvironmentBadge env="lab-02" />);

    expect(screen.getByTitle("Environment: lab-02").textContent).toBe("lab-02");
  });

  it("uses the medium size unless the caller sets the classes", () => {
    const { rerender } = render(<EnvironmentBadge env="lab-02" />);
    expect(screen.getByTitle("Environment: lab-02").className).toContain("badge-md");

    rerender(<EnvironmentBadge env="lab-02" className="badge-sm" />);
    const badge = screen.getByTitle("Environment: lab-02");
    expect(badge.className).toContain("badge-sm");
    expect(badge.className).not.toContain("badge-md");
  });

  it("renders nothing when the environment is empty", () => {
    render(<EnvironmentBadge env="" />);

    expect(screen.queryByTitle(/^Environment:/)).toBeNull();
  });
});

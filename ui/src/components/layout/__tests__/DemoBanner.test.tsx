import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { DemoBanner } from "@/components/layout/DemoBanner";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

describe("DemoBanner", () => {
  it("says the demo is read-only and links to the local setup guide", async () => {
    const { container } = render(<DemoBanner />);

    expect(screen.getByRole("complementary", { name: "Demo notice" })).toHaveTextContent(
      "Read-only demo",
    );
    expect(screen.getByRole("link", { name: "Run QDash locally" })).toHaveAttribute(
      "href",
      "https://oqtopus-team.github.io/qdash/user-guide/setup/native/",
    );
    await expectNoA11yViolations(container);
  });
});

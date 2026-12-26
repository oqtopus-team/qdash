import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { FeatureUnavailableNotice } from "../FeatureUnavailableNotice";

afterEach(cleanup);

describe("FeatureUnavailableNotice", () => {
  it("says what is unavailable, why, and what that means here", async () => {
    const { container } = render(
      <FeatureUnavailableNotice title="Agent is not available" reason="Docker Compose only.">
        Stored chats stay readable.
      </FeatureUnavailableNotice>,
    );

    const notice = screen.getByRole("note");
    expect(notice).toHaveTextContent("Agent is not available");
    expect(notice).toHaveTextContent("Docker Compose only.");
    expect(notice).toHaveTextContent("Stored chats stay readable.");
    await expectNoA11yViolations(container);
  });
});

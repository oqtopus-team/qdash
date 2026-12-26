import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { DisabledReason } from "../DisabledReason";

const REASON = "Docker Compose only.";

afterEach(cleanup);

function renderDisabled(onCardClick = vi.fn()) {
  const view = render(
    <div onClick={onCardClick}>
      <DisabledReason reason={REASON}>
        <button type="button" disabled>
          Run
        </button>
      </DisabledReason>
    </div>,
  );
  return { ...view, onCardClick, wrapper: screen.getByRole("group") };
}

describe("DisabledReason", () => {
  it("describes the disabled control and shows the reason on keyboard focus", async () => {
    const { container, wrapper } = renderDisabled();
    expect(screen.getByRole("button", { name: "Run" })).toHaveAccessibleDescription(REASON);
    expect(screen.queryByRole("tooltip")).toBeNull();

    act(() => wrapper.focus());

    expect(screen.getByRole("tooltip")).toHaveTextContent(REASON);
    await expectNoA11yViolations(container);
  });

  it("shows the reason on a tap without activating what is around it", () => {
    const { onCardClick, wrapper } = renderDisabled();

    // A touch: Radix ignores its pointer, so only the click can open the tooltip.
    fireEvent.pointerDown(wrapper, { pointerType: "touch" });
    fireEvent.click(wrapper);

    expect(screen.getByRole("tooltip")).toHaveTextContent(REASON);
    expect(onCardClick).not.toHaveBeenCalled();
  });

  it("adds nothing around a control that works", () => {
    const { container } = render(
      <DisabledReason reason={null}>
        <button type="button">Run</button>
      </DisabledReason>,
    );
    expect(container.innerHTML).toBe('<button type="button">Run</button>');
  });
});

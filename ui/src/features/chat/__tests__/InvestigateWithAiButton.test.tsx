import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";
import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { InvestigateWithAiButton } from "../InvestigateWithAiButton";

const investigate = vi.fn();
let dock: { investigate: typeof investigate } | null = { investigate };

vi.mock("@/contexts/ChatDockContext", () => ({
  useOptionalChatDock: () => dock,
}));

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

afterEach(() => {
  cleanup();
  resetFeatures();
  investigate.mockClear();
  dock = { investigate };
});

describe("InvestigateWithAiButton", () => {
  it("starts the investigation on the chosen surface without selecting the card around it", () => {
    const onCardClick = vi.fn();
    const target = { executionId: "exec-1", taskId: "task-1" };
    render(
      <div onClick={onCardClick}>
        <InvestigateWithAiButton target={target} surface="mini" />
      </div>,
    );

    fireEvent.click(screen.getByRole("button", { name: "Investigate with AI" }));

    expect(investigate).toHaveBeenCalledTimes(1);
    expect(investigate).toHaveBeenCalledWith(target, "mini");
    expect(onCardClick).not.toHaveBeenCalled();
  });

  it("is disabled with the reason on a server without the Agent Runtime", async () => {
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    const { container } = render(<InvestigateWithAiButton target={{ executionId: "exec-1" }} />);

    const button = screen.getByRole("button", { name: "Investigate with AI" });
    expect(button).toBeDisabled();
    expect(button).toHaveAccessibleDescription("Docker Compose only.");
    // The button itself takes no pointer or focus; what surrounds it shows the reason.
    act(() => screen.getByRole("group").focus());
    expect(screen.getByRole("tooltip")).toHaveTextContent("Docker Compose only.");
    await expectNoA11yViolations(container);
  });

  it("renders nothing without an execution or without the chat dock", () => {
    const { container, rerender } = render(<InvestigateWithAiButton target={null} />);
    expect(container.innerHTML).toBe("");

    dock = null;
    rerender(<InvestigateWithAiButton target={{ executionId: "exec-1" }} />);
    expect(container.innerHTML).toBe("");
  });
});

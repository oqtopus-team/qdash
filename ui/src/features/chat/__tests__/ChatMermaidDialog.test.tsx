import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { ChatMermaidDialog } from "../ChatMermaidDialog";

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), success: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.success, error: mocks.error }),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe("ChatMermaidDialog", () => {
  it("copies the diagram source and confirms it on the button", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    render(
      <ChatMermaidDialog diagram={{ svg: "<svg></svg>", source: "graph TD" }} onClose={vi.fn()} />,
    );
    const button = screen.getByRole("button", { name: "Copy source" });

    fireEvent.click(button);
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("Diagram source copied"));
    expect(mocks.copyText).toHaveBeenCalledWith("graph TD");
    expect(button.querySelector('[data-icon="inline-start"] [data-state="copied"]')).not.toBeNull();
    await expectNoA11yViolations();
  });
});

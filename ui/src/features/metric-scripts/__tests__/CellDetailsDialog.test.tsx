import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { CellDetailsDialog } from "../render/CellDetailsDialog";
import { pairCell } from "./fixtures";

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), success: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: mocks.success, error: mocks.error }),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

const metric = { title: "ZX90 fidelity", unit: "%" };

describe("CellDetailsDialog", () => {
  it("confirms the copy, and starts over for the next cell", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    const props = { metric, onOpenChange: vi.fn() };
    const { rerender } = render(
      <CellDetailsDialog {...props} cell={pairCell("2", "3", { value: 99.1 })} />,
    );
    const button = screen.getByRole("button", { name: "Copy all" });

    fireEvent.click(button);
    await waitFor(() => expect(mocks.success).toHaveBeenCalledWith("Copied cell details"));
    expect(mocks.copyText.mock.calls[0][0]).toContain("Value: 99.1");
    expect(button.querySelector('[data-icon="inline-start"] [data-state="copied"]')).not.toBeNull();
    await expectNoA11yViolations();

    rerender(<CellDetailsDialog {...props} cell={null} />);
    rerender(<CellDetailsDialog {...props} cell={pairCell("4", "5", { value: 98 })} />);
    expect(
      screen.getByRole("button", { name: "Copy all" }).querySelector('[data-state="copied"]'),
    ).toBeNull();
  });
});

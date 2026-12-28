import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectListCard } from "@/features/settings/ProjectListCard";
import { expectNoA11yViolations } from "@/test/a11y";

const mocks = vi.hoisted(() => ({ copyText: vi.fn(), error: vi.fn() }));

vi.mock("@/lib/utils/clipboard", () => ({ copyText: mocks.copyText }));
vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: mocks.error }),
}));
vi.mock("@/contexts/AuthContext", () => ({ useAuth: () => ({ user: null }) }));
vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({
    projects: [
      { project_id: "proj-a", name: "Lab A", role: "owner" },
      { project_id: "proj-b", name: "Lab B", role: "viewer" },
    ],
    projectId: "proj-a",
    switchProject: vi.fn(),
  }),
}));

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

function renderCard() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ProjectListCard />
    </QueryClientProvider>,
  );
}

describe("ProjectListCard", () => {
  it("copies a project ID and confirms it only on that project's button", async () => {
    mocks.copyText.mockResolvedValue(undefined);
    renderCard();
    const copyA = screen.getByRole("button", { name: "Copy the ID of Lab A" });
    const copyB = screen.getByRole("button", { name: "Copy the ID of Lab B" });

    fireEvent.click(copyB);
    await waitFor(() => expect(copyB.querySelector('[data-state="copied"]')).not.toBeNull());
    expect(mocks.copyText).toHaveBeenCalledWith("proj-b");
    expect(copyA.querySelector('[data-state="copied"]')).toBeNull();
    // Icon-only buttons take no optical spacing hook.
    expect(copyB.querySelector("[data-icon]")).toBeNull();
    await expectNoA11yViolations();
  });

  it("drops the confirmation when a retry fails", async () => {
    mocks.copyText.mockResolvedValueOnce(undefined).mockRejectedValueOnce(new Error("denied"));
    renderCard();
    const copyA = screen.getByRole("button", { name: "Copy the ID of Lab A" });

    fireEvent.click(copyA);
    await waitFor(() => expect(copyA.querySelector('[data-state="copied"]')).not.toBeNull());
    fireEvent.click(copyA);
    await waitFor(() => expect(mocks.error).toHaveBeenCalledWith("Failed to copy project ID"));
    await waitFor(() => expect(copyA.querySelector('[data-state="copied"]')).toBeNull());
  });

  it("reports a failed copy without confirming it", async () => {
    mocks.copyText.mockRejectedValue(new Error("denied"));
    renderCard();
    const copyA = screen.getByRole("button", { name: "Copy the ID of Lab A" });

    fireEvent.click(copyA);
    await waitFor(() => expect(mocks.error).toHaveBeenCalledWith("Failed to copy project ID"));
    expect(copyA.querySelector('[data-state="copied"]')).toBeNull();
  });
});

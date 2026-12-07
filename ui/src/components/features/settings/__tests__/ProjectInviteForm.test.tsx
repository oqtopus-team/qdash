import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ProjectInviteForm } from "@/components/features/settings/ProjectInviteForm";

function usernameInput() {
  return screen.getByRole("textbox", { name: "Username" }) as HTMLInputElement;
}

function roleSelect() {
  return screen.getByRole("combobox", { name: "Role" }) as HTMLSelectElement;
}

describe("ProjectInviteForm", () => {
  afterEach(() => {
    cleanup();
  });

  it("shows a username error instead of submitting a blank username", async () => {
    const onInvite = vi.fn();
    render(<ProjectInviteForm onInvite={onInvite} />);

    fireEvent.change(usernameInput(), { target: { value: "   " } });
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    expect(await screen.findByText("Enter a username.")).toBeTruthy();
    expect(usernameInput().getAttribute("aria-invalid")).toBe("true");
    expect(onInvite).not.toHaveBeenCalled();
  });

  it("submits the trimmed username and role, then resets the form", async () => {
    const onInvite = vi.fn().mockResolvedValue(undefined);
    render(<ProjectInviteForm onInvite={onInvite} />);

    fireEvent.change(usernameInput(), { target: { value: "  alice  " } });
    fireEvent.change(roleSelect(), { target: { value: "editor" } });
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    await waitFor(() =>
      expect(onInvite).toHaveBeenCalledWith({
        username: "alice",
        role: "editor",
      }),
    );
    await waitFor(() => expect(usernameInput().value).toBe(""));
    expect(roleSelect().value).toBe("viewer");
  });

  it("keeps the entered values when the invite fails", async () => {
    const onInvite = vi.fn().mockRejectedValue(new Error("User not found"));
    render(<ProjectInviteForm onInvite={onInvite} />);

    fireEvent.change(usernameInput(), { target: { value: "ghost" } });
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    await waitFor(() => expect(onInvite).toHaveBeenCalledTimes(1));
    expect(usernameInput().value).toBe("ghost");
    expect(screen.queryByText("Enter a username.")).toBeNull();
  });

  it("disables submission while another member change is pending", () => {
    render(<ProjectInviteForm onInvite={vi.fn()} disabled />);

    expect((screen.getByRole("button", { name: "Add Member" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });
});

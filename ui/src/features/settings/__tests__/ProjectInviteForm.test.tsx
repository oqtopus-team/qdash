import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ProjectInviteForm } from "@/features/settings/ProjectInviteForm";
import { expectNoA11yViolations } from "@/test/a11y";

function usernameInput() {
  return screen.getByRole("textbox", { name: "Username" }) as HTMLInputElement;
}

/** The trigger of the role select. */
function roleSelect() {
  return screen.getByRole("combobox", { name: "Role" });
}

/** Opens the role list and picks a role; Base UI commits a mouse click only after a pointerdown. */
function pickRole(name: string) {
  fireEvent.click(roleSelect());
  const option = screen.getByRole("option", { name });
  fireEvent.pointerDown(option, { pointerType: "mouse" });
  fireEvent.click(option);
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
    pickRole("Editor");
    expect(roleSelect().textContent).toContain("Editor");
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    await waitFor(() =>
      expect(onInvite).toHaveBeenCalledWith({
        username: "alice",
        role: "editor",
      }),
    );
    await waitFor(() => expect(usernameInput().value).toBe(""));
    expect(roleSelect().textContent).toContain("Viewer");
    expect(onInvite).toHaveBeenCalledTimes(1);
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

  it("invites as a Viewer unless another role is picked", async () => {
    const onInvite = vi.fn().mockResolvedValue(undefined);
    render(<ProjectInviteForm onInvite={onInvite} />);

    expect(roleSelect().textContent).toContain("Viewer");
    fireEvent.change(usernameInput(), { target: { value: "bob" } });
    fireEvent.click(screen.getByRole("button", { name: "Add Member" }));

    await waitFor(() => expect(onInvite).toHaveBeenCalledWith({ username: "bob", role: "viewer" }));
  });

  it("has no blocking accessibility violations, with the role list closed and open", async () => {
    render(<ProjectInviteForm onInvite={vi.fn()} />);
    await expectNoA11yViolations();

    fireEvent.click(roleSelect());
    expect(screen.getByRole("option", { name: "Editor" })).toBeTruthy();
    await act(async () => {
      await expectNoA11yViolations();
    });
  });

  it("disables submission while another member change is pending", () => {
    render(<ProjectInviteForm onInvite={vi.fn()} disabled />);

    expect((screen.getByRole("button", { name: "Add Member" }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });
});

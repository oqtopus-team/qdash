import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { GlobalKeyboardShortcuts } from "@/components/layout/GlobalKeyboardShortcuts";
import { openKeyboardShortcutsHelp } from "@/components/layout/keyboardShortcuts";
import { expectNoA11yViolations } from "@/test/a11y";

const push = vi.fn();
const toggleSidebar = vi.fn();
const mockCanEdit = vi.hoisted(() => vi.fn(() => true));
const mockPathname = vi.hoisted(() => vi.fn(() => "/home"));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push }),
  usePathname: () => mockPathname(),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ canEdit: mockCanEdit() }),
}));

vi.mock("@/contexts/SidebarContext", () => ({
  useSidebar: () => ({ toggleSidebar }),
}));

function press(key: string, init: KeyboardEventInit = {}) {
  fireEvent.keyDown(document.activeElement ?? window, {
    key,
    bubbles: true,
    ...init,
  });
}

describe("GlobalKeyboardShortcuts", () => {
  beforeEach(() => {
    document.body.focus();
  });

  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    vi.useRealTimers();
    mockCanEdit.mockReturnValue(true);
    mockPathname.mockReturnValue("/home");
    document.body.innerHTML = "";
  });

  it("opens the help dialog with ? and closes it with Escape", async () => {
    render(<GlobalKeyboardShortcuts />);

    press("?", { shiftKey: true });

    const dialog = screen.getByRole("dialog", { name: "Keyboard shortcuts" });
    expect(screen.getByText("Toggle sidebar")).toBeTruthy();
    expect(screen.getByText("Go to Chip")).toBeTruthy();
    const commandMode = screen.getByText("Open command palette in command mode").parentElement;
    expect(
      Array.from(commandMode?.querySelectorAll("kbd") ?? [], (key) => key.textContent),
    ).toEqual(["Ctrl", "Shift", "K"]);
    await expectNoA11yViolations();

    fireEvent.keyDown(dialog, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("closes the help dialog with ? and the close button", () => {
    render(<GlobalKeyboardShortcuts />);

    press("?", { shiftKey: true });
    press("?", { shiftKey: true });
    expect(screen.queryByRole("dialog")).toBeNull();

    act(() => openKeyboardShortcutsHelp());
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("returns focus to the previously focused element when the dialog closes", async () => {
    render(<GlobalKeyboardShortcuts />);
    const before = document.createElement("button");
    before.textContent = "Before";
    document.body.appendChild(before);
    before.focus();

    press("?", { shiftKey: true });
    expect(document.activeElement).not.toBe(before);
    fireEvent.keyDown(screen.getByRole("dialog"), { key: "Escape" });

    expect(screen.queryByRole("dialog")).toBeNull();
    await waitFor(() => expect(document.activeElement).toBe(before));
  });

  it("returns focus to the element a caller hands over, such as the palette opener", async () => {
    render(<GlobalKeyboardShortcuts />);
    const opener = document.createElement("button");
    opener.textContent = "Commands";
    document.body.appendChild(opener);

    act(() => openKeyboardShortcutsHelp(opener));
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => expect(document.activeElement).toBe(opener));
  });

  it("cancels a pending chord when the route changes", () => {
    const { rerender } = render(<GlobalKeyboardShortcuts />);

    press("g");
    expect(screen.getByRole("status")).toBeTruthy();
    mockPathname.mockReturnValue("/chip");
    rerender(<GlobalKeyboardShortcuts />);

    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(push).not.toHaveBeenCalled();
  });

  it("toggles the sidebar with [", () => {
    render(<GlobalKeyboardShortcuts />);

    press("[");

    expect(toggleSidebar).toHaveBeenCalledOnce();
  });

  it("navigates with g chords and shows a pending indicator", () => {
    render(<GlobalKeyboardShortcuts />);

    press("g");
    expect(screen.getByRole("status").textContent).toContain("then key");
    press("c");
    expect(push).toHaveBeenLastCalledWith("/chip");
    expect(screen.queryByRole("status")).toBeNull();

    press("g");
    press("e");
    expect(push).toHaveBeenLastCalledWith("/execution");

    press("g");
    press("w");
    expect(push).toHaveBeenLastCalledWith("/workflow");
  });

  it("hides and ignores the workflow chord for members who cannot edit", () => {
    mockCanEdit.mockReturnValue(false);
    render(<GlobalKeyboardShortcuts />);

    press("g");
    press("w");
    expect(push).not.toHaveBeenCalled();

    press("?", { shiftKey: true });
    expect(screen.queryByText("Go to Workflow")).toBeNull();
    expect(screen.getByText("Go to Forum")).toBeTruthy();
  });

  it("cancels the chord on Escape and after the timeout", () => {
    vi.useFakeTimers();
    render(<GlobalKeyboardShortcuts />);

    press("g");
    press("Escape");
    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(push).not.toHaveBeenCalled();

    press("g");
    act(() => vi.advanceTimersByTime(999));
    expect(screen.getByRole("status")).toBeTruthy();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(push).not.toHaveBeenCalled();
  });

  it.each([
    ["input", () => document.createElement("input")],
    ["textarea", () => document.createElement("textarea")],
    [
      "contenteditable",
      () => {
        const element = document.createElement("div");
        element.setAttribute("contenteditable", "true");
        element.tabIndex = 0;
        return element;
      },
    ],
  ])("ignores shortcuts while focus is in %s", (_name, create) => {
    render(<GlobalKeyboardShortcuts />);
    const field = create();
    document.body.appendChild(field);
    field.focus();

    press("?", { shiftKey: true });
    press("[");
    press("g");
    press("c");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("ignores shortcuts while another dialog is open", () => {
    render(<GlobalKeyboardShortcuts />);
    const otherDialog = document.createElement("div");
    otherDialog.setAttribute("role", "dialog");
    document.body.appendChild(otherDialog);

    press("?", { shiftKey: true });
    press("[");
    press("g");
    press("c");

    expect(screen.queryByRole("dialog", { name: "Keyboard shortcuts" })).toBeNull();
    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });

  it("ignores keys with modifiers", () => {
    render(<GlobalKeyboardShortcuts />);

    press("[", { ctrlKey: true });
    press("g", { metaKey: true });
    press("c");

    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(push).not.toHaveBeenCalled();
  });
});

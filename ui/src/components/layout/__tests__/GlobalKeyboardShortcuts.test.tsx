import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { GlobalKeyboardShortcuts } from "@/components/layout/GlobalKeyboardShortcuts";
import { openKeyboardShortcutsHelp } from "@/components/layout/keyboardShortcuts";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

const toggleSidebar = vi.fn();
const mockCanEdit = vi.hoisted(() => vi.fn(() => true));

/** The router's navigate spy from the latest render. */
let navigate: ReturnType<typeof renderWithRouter>["navigate"];

function renderShortcuts() {
  const result = renderWithRouter(<GlobalKeyboardShortcuts />, { url: "/home" });
  navigate = result.navigate;
  return result;
}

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
    document.body.innerHTML = "";
  });

  it("opens the help dialog with ? and closes it with Escape", async () => {
    renderShortcuts();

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
    renderShortcuts();

    press("?", { shiftKey: true });
    press("?", { shiftKey: true });
    expect(screen.queryByRole("dialog")).toBeNull();

    act(() => openKeyboardShortcutsHelp());
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("returns focus to the previously focused element when the dialog closes", async () => {
    renderShortcuts();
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
    renderShortcuts();
    const opener = document.createElement("button");
    opener.textContent = "Commands";
    document.body.appendChild(opener);

    act(() => openKeyboardShortcutsHelp(opener));
    fireEvent.click(screen.getByRole("button", { name: "Close" }));

    await waitFor(() => expect(document.activeElement).toBe(opener));
  });

  it("cancels a pending chord when the route changes", async () => {
    const { setUrl } = renderShortcuts();

    press("g");
    expect(screen.getByRole("status")).toBeTruthy();
    await setUrl("/chip");

    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(navigate).not.toHaveBeenCalled();
  });

  it("toggles the sidebar with [", () => {
    renderShortcuts();

    press("[");

    expect(toggleSidebar).toHaveBeenCalledOnce();
  });

  it("navigates with g chords and shows a pending indicator", () => {
    renderShortcuts();

    press("g");
    expect(screen.getByRole("status").textContent).toContain("then key");
    press("c");
    expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/chip" }));
    expect(screen.queryByRole("status")).toBeNull();

    press("g");
    press("e");
    expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/execution" }));

    press("g");
    press("w");
    expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/workflow" }));
  });

  it("hides and ignores the workflow chord for members who cannot edit", () => {
    mockCanEdit.mockReturnValue(false);
    renderShortcuts();

    press("g");
    press("w");
    expect(navigate).not.toHaveBeenCalled();

    press("?", { shiftKey: true });
    expect(screen.queryByText("Go to Workflow")).toBeNull();
    expect(screen.getByText("Go to Forum")).toBeTruthy();
  });

  it("cancels the chord on Escape and after the timeout", () => {
    vi.useFakeTimers();
    renderShortcuts();

    press("g");
    press("Escape");
    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(navigate).not.toHaveBeenCalled();

    press("g");
    act(() => vi.advanceTimersByTime(999));
    expect(screen.getByRole("status")).toBeTruthy();
    act(() => vi.advanceTimersByTime(1));
    expect(screen.queryByRole("status")).toBeNull();
    press("c");
    expect(navigate).not.toHaveBeenCalled();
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
    renderShortcuts();
    const field = create();
    document.body.appendChild(field);
    field.focus();

    press("?", { shiftKey: true });
    press("[");
    press("g");
    press("c");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("ignores shortcuts while another dialog is open", () => {
    renderShortcuts();
    const otherDialog = document.createElement("div");
    otherDialog.setAttribute("role", "dialog");
    document.body.appendChild(otherDialog);

    press("?", { shiftKey: true });
    press("[");
    press("g");
    press("c");

    expect(screen.queryByRole("dialog", { name: "Keyboard shortcuts" })).toBeNull();
    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("ignores keys with modifiers", () => {
    renderShortcuts();

    press("[", { ctrlKey: true });
    press("g", { metaKey: true });
    press("c");

    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });
});

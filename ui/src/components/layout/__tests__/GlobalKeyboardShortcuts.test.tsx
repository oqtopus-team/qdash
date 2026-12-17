import { DEFAULT_SEQUENCE_TIMEOUT, HotkeysProvider } from "@tanstack/react-hotkeys";
import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { GlobalKeyboardShortcuts } from "@/components/layout/GlobalKeyboardShortcuts";
import { openKeyboardShortcutsHelp } from "@/components/layout/keyboardShortcuts";
import { appHotkeys } from "@/lib/appHotkeys";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

const toggleSidebar = vi.fn();
const mockCanEdit = vi.hoisted(() => vi.fn(() => true));

/** The router's navigate spy from the latest render. */
let navigate: ReturnType<typeof renderWithRouter>["navigate"];

function AppHotkeys({ children }: { children: ReactNode }) {
  return <HotkeysProvider appHotkeys={appHotkeys}>{children}</HotkeysProvider>;
}

function renderShortcuts() {
  const result = renderWithRouter(<GlobalKeyboardShortcuts />, {
    url: "/home",
    wrapper: AppHotkeys,
  });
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
    expect(screen.getByRole("status").textContent).toBe("Gthen key…");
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
    act(() => vi.advanceTimersByTime(DEFAULT_SEQUENCE_TIMEOUT - 1));
    expect(screen.getByRole("status")).toBeTruthy();
    // The manager clears progress on the first tick past the timeout.
    act(() => vi.advanceTimersByTime(2));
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

  it.each([
    ["a menu", '<div role="menu" tabindex="0"><span tabindex="0" data-focus></span></div>'],
    ["a combobox", '<div role="combobox" tabindex="0" data-focus></div>'],
    ["the Monaco editor", '<div class="monaco-editor"><div tabindex="0" data-focus></div></div>'],
    ["a BlockNote editor", '<div class="bn-editor"><div tabindex="0" data-focus></div></div>'],
  ])("ignores single-key shortcuts while focus is in %s", (_name, markup) => {
    renderShortcuts();
    const host = document.createElement("div");
    host.innerHTML = markup;
    document.body.appendChild(host);
    host.querySelector<HTMLElement>("[data-focus]")?.focus();

    press("?", { shiftKey: true });
    press("[");
    press("g");
    press("c");

    expect(screen.queryByRole("dialog")).toBeNull();
    expect(toggleSidebar).not.toHaveBeenCalled();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("lists page shortcuts from the app hotkey catalog with platform labels", () => {
    renderShortcuts();

    press("?", { shiftKey: true });

    const keysOf = (label: string) =>
      Array.from(
        screen.getByText(label).parentElement?.querySelectorAll("kbd") ?? [],
        (key) => key.textContent,
      );
    expect(screen.getByRole("heading", { name: "Workflow editor" })).toBeTruthy();
    expect(keysOf("Save script")).toEqual(["Ctrl", "S"]);
    expect(keysOf("Go to Chip")).toEqual(["G", "C"]);
    expect(keysOf("Close dialog / clear search")).toEqual(["Esc"]);
  });

  it("cancels a pending chord when focus moves into a field and back out", () => {
    renderShortcuts();
    const field = document.createElement("input");
    document.body.appendChild(field);

    press("g");
    expect(screen.getByRole("status")).toBeTruthy();
    act(() => field.focus());
    press("x");
    act(() => field.blur());
    press("c");

    expect(screen.queryByRole("status")).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it("cancels a pending chord when a key is pressed while a modal is open", () => {
    renderShortcuts();
    const otherDialog = document.createElement("div");
    otherDialog.setAttribute("role", "dialog");

    press("g");
    document.body.appendChild(otherDialog);
    press("x");
    otherDialog.remove();
    press("c");

    expect(screen.queryByRole("status")).toBeNull();
    expect(navigate).not.toHaveBeenCalled();
  });

  it.each([
    [
      "a read-only input",
      () => {
        const input = document.createElement("input");
        input.readOnly = true;
        return input;
      },
    ],
    [
      "a checkbox",
      () => {
        const input = document.createElement("input");
        input.type = "checkbox";
        return input;
      },
    ],
    ["a select", () => document.createElement("select")],
  ])("ignores single-key shortcuts while focus is in %s", (_name, create) => {
    renderShortcuts();
    const control = create();
    document.body.appendChild(control);
    control.focus();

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

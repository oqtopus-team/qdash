import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GlobalCommandPalette } from "@/components/layout/GlobalCommandPalette";
import { subscribeOpenKeyboardShortcutsHelp } from "@/components/layout/keyboardShortcuts";
import {
  chip,
  error,
  mockCanEdit,
  mockPathname,
  openGeneralChat,
  openPalette,
  push,
  resetCommandPaletteDoubles,
  success,
  type,
} from "./commandPaletteTestUtils";

vi.mock(
  "next/navigation",
  async () => (await import("./commandPaletteTestUtils")).mockModules["next/navigation"],
);
vi.mock(
  "@/hooks/useMetricsConfig",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/hooks/useMetricsConfig"],
);
vi.mock(
  "@/client/task-file/task-file",
  async () =>
    (await import("./commandPaletteTestUtils")).mockModules["@/client/task-file/task-file"],
);
vi.mock(
  "@/client/flow/flow",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/client/flow/flow"],
);
vi.mock(
  "@/client/task/task",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/client/task/task"],
);
vi.mock(
  "@/client/dashboard/dashboard",
  async () =>
    (await import("./commandPaletteTestUtils")).mockModules["@/client/dashboard/dashboard"],
);
vi.mock(
  "@/client/forum/forum",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/client/forum/forum"],
);
vi.mock(
  "@/client/calibration-session/calibration-session",
  async () =>
    (await import("./commandPaletteTestUtils")).mockModules[
      "@/client/calibration-session/calibration-session"
    ],
);
vi.mock(
  "@/client/chip/chip",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/client/chip/chip"],
);
vi.mock(
  "@/client/execution/execution",
  async () =>
    (await import("./commandPaletteTestUtils")).mockModules["@/client/execution/execution"],
);
vi.mock(
  "@/contexts/AuthContext",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/contexts/AuthContext"],
);
vi.mock(
  "@/contexts/ProjectContext",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/contexts/ProjectContext"],
);
vi.mock(
  "@/contexts/ChatDockContext",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/contexts/ChatDockContext"],
);
vi.mock(
  "@/contexts/ThemeContext",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/contexts/ThemeContext"],
);
vi.mock(
  "@/components/ui/Toast",
  async () => (await import("./commandPaletteTestUtils")).mockModules["@/components/ui/Toast"],
);

function mockClipboard(writeText: ReturnType<typeof vi.fn>) {
  vi.stubGlobal(
    "navigator",
    new Proxy(navigator, {
      get(target, property) {
        if (property === "clipboard") return { writeText };
        return Reflect.get(target, property, target);
      },
    }),
  );
}

describe("GlobalCommandPalette", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    resetCommandPaletteDoubles();
  });

  describe("opening and the default list", () => {
    it("opens with the platform shortcut and navigates to a selected page", () => {
      render(<GlobalCommandPalette />);
      openPalette();
      expect(screen.getByRole("dialog")).toBeTruthy();

      fireEvent.click(screen.getByRole("option", { name: "Overview" }));

      expect(push).toHaveBeenCalledWith("/overview");
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("ignores shortcut repeats and IME composition", () => {
      render(<GlobalCommandPalette />);
      fireEvent.keyDown(window, { key: "k", metaKey: true, isComposing: true });
      expect(screen.queryByRole("dialog")).toBeNull();
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });
      fireEvent.keyDown(window, { key: "k", ctrlKey: true, repeat: true });
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("lists create actions first and focuses the search input", () => {
      mockCanEdit.mockReturnValue(true);
      render(<GlobalCommandPalette />);
      const input = openPalette();

      expect(document.activeElement).toBe(input);
      const options = screen.getAllByRole("option");
      expect(options[0].textContent).toContain("Create new workflow");
      expect(options[1].textContent).toContain("Create new thread");
      expect(options[0].getAttribute("aria-selected")).toBe("true");
    });

    it("keeps themes and projects behind drill-down commands instead of the root list", () => {
      render(<GlobalCommandPalette />);
      openPalette();

      expect(screen.queryByRole("option", { name: "Use dark theme" })).toBeNull();
      expect(screen.queryByRole("option", { name: /Calibration lab/ })).toBeNull();
      expect(screen.getByRole("option", { name: "Change theme…" })).toBeTruthy();
      expect(screen.getByRole("option", { name: "Switch project…" })).toBeTruthy();
      expect(screen.getByRole("option", { name: /Show search modes/ })).toBeTruthy();
    });

    it("hides pages unavailable to the current user", () => {
      render(<GlobalCommandPalette />);
      fireEvent.click(screen.getByRole("button", { name: "Open navigation search" }));

      expect(screen.queryByRole("option", { name: "Workflow" })).toBeNull();
      expect(screen.queryByRole("option", { name: "Admin" })).toBeNull();
      expect(screen.getByRole("option", { name: "Settings" })).toBeTruthy();
    });

    it("opens the new workflow editor without saving anything for an editor", () => {
      mockCanEdit.mockReturnValue(true);
      render(<GlobalCommandPalette />);
      fireEvent.keyDown(openPalette(), { key: "Enter", keyCode: 13 });

      expect(push).toHaveBeenCalledOnce();
      expect(push).toHaveBeenCalledWith("/workflow/new");
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("offers a viewer only the thread action, since workflows need write access", () => {
      render(<GlobalCommandPalette />);
      const input = openPalette();

      expect(screen.queryByRole("option", { name: /Create new workflow/ })).toBeNull();
      const [first] = screen.getAllByRole("option");
      expect(first.textContent).toContain("Create new thread");
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
      expect(push).toHaveBeenCalledWith("/forum/new");
    });

    it("keeps the forum list filters when creating a thread from the forum", () => {
      mockPathname.mockReturnValue("/forum");
      window.history.replaceState({}, "", "/forum?status=open&category=question");
      render(<GlobalCommandPalette />);
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /Create new thread/ }));

      expect(push).toHaveBeenCalledWith(
        `/forum/new?from=${encodeURIComponent("status=open&category=question")}`,
      );
    });

    it("moves through results with the arrow keys and runs the selection with Enter", async () => {
      mockCanEdit.mockReturnValue(true);
      render(<GlobalCommandPalette />);
      const input = openPalette();

      fireEvent.keyDown(input, { key: "ArrowDown" });
      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: /Create new thread/ }).getAttribute("aria-selected"),
        ).toBe("true"),
      );
      // The list loops: up from the first result reaches the modes entry at the end.
      fireEvent.keyDown(input, { key: "ArrowUp" });
      fireEvent.keyDown(input, { key: "ArrowUp" });
      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: /Show search modes/ }).getAttribute("aria-selected"),
        ).toBe("true"),
      );
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
      expect(chip("? Modes")).toBeTruthy();
    });

    it("closes with Escape and returns focus to the trigger", async () => {
      render(<GlobalCommandPalette />);
      const trigger = screen.getByRole("button", {
        name: "Open navigation search",
      });
      trigger.focus();
      fireEvent.click(trigger);
      const input = screen.getByRole("combobox");
      expect(document.activeElement).toBe(input);

      fireEvent.keyDown(input, { key: "Escape" });

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(trigger));
      expect(push).not.toHaveBeenCalled();
    });

    it("returns focus to the element focused before the shortcut opened the palette", async () => {
      const field = document.createElement("input");
      document.body.appendChild(field);
      field.focus();
      render(<GlobalCommandPalette />);

      openPalette({ ctrlKey: true });
      expect(document.activeElement).toBe(screen.getByRole("combobox"));
      fireEvent.keyDown(window, { key: "k", ctrlKey: true });

      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(field));
      field.remove();
    });

    it("starts fresh each time it opens", () => {
      render(<GlobalCommandPalette />);
      type(openPalette(), ">");
      expect(chip("> Commands")).toBeTruthy();
      fireEvent.keyDown(window, { key: "k", metaKey: true });
      expect(screen.queryByRole("dialog")).toBeNull();

      const input = openPalette();
      expect(chip("> Commands")).toBeNull();
      expect(input.value).toBe("");
    });
  });

  describe("actions", () => {
    it("copies the full page link including filters and confirms completion", async () => {
      const writeText = vi.fn().mockResolvedValue(undefined);
      mockClipboard(writeText);
      window.history.replaceState({}, "", "/metrics?project=project-1&chip=chip-1#results");
      render(<GlobalCommandPalette />);
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Copy current page link" }));
      await waitFor(() => expect(success).toHaveBeenCalledWith("Page link copied"));
      expect(writeText).toHaveBeenCalledWith(window.location.href);
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("keeps the palette open and reports a clipboard failure", async () => {
      mockClipboard(vi.fn().mockRejectedValue(new Error("Permission denied")));
      render(<GlobalCommandPalette />);
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Copy current page link" }));
      await waitFor(() => expect(error).toHaveBeenCalledOnce());
      expect(success).not.toHaveBeenCalled();
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("copies the page link over HTTP when the Clipboard API is unavailable", async () => {
      vi.stubGlobal(
        "navigator",
        new Proxy(navigator, {
          get(target, property) {
            if (property === "clipboard") return undefined;
            return Reflect.get(target, property, target);
          },
        }),
      );
      let copiedValue: string | undefined;
      Object.defineProperty(document, "execCommand", {
        configurable: true,
        writable: true,
        value: vi.fn(() => {
          copiedValue = (document.activeElement as HTMLTextAreaElement | null)?.value;
          return true;
        }),
      });

      try {
        render(<GlobalCommandPalette />);
        openPalette();
        fireEvent.click(screen.getByRole("option", { name: "Copy current page link" }));
        await waitFor(() => expect(success).toHaveBeenCalledWith("Page link copied"));
        expect(copiedValue).toBe(window.location.href);
        expect(error).not.toHaveBeenCalled();
      } finally {
        Reflect.deleteProperty(document, "execCommand");
      }
    });

    it("closes and opens the shortcuts help dialog with focus returning to its opener", async () => {
      const onOpenHelp = vi.fn();
      const unsubscribe = subscribeOpenKeyboardShortcutsHelp(onOpenHelp);
      try {
        render(<GlobalCommandPalette />);
        const opener = screen.getByRole("button", {
          name: "Open navigation search",
        });
        fireEvent.click(opener);
        fireEvent.click(screen.getByRole("option", { name: /Keyboard shortcuts/ }));
        expect(screen.queryByRole("dialog")).toBeNull();
        await waitFor(() => expect(onOpenHelp).toHaveBeenCalledWith(opener));
      } finally {
        unsubscribe();
      }
    });

    it("opens the agent chat through the chat dock and closes the palette", () => {
      render(<GlobalCommandPalette />);
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Open agent chat" }));

      expect(openGeneralChat).toHaveBeenCalledOnce();
      expect(push).not.toHaveBeenCalled();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it.each(["agent", "chat", "ai", "チャット", "エージェント"])(
      "finds the agent chat action by %s",
      async (query) => {
        render(<GlobalCommandPalette />);
        type(openPalette(), query);

        await waitFor(() =>
          expect(screen.queryByRole("option", { name: "Create new thread" })).toBeNull(),
        );
        fireEvent.click(screen.getByRole("option", { name: "Open agent chat" }));
        expect(openGeneralChat).toHaveBeenCalledOnce();
        expect(screen.queryByRole("dialog")).toBeNull();
      },
    );

    it("runs the agent chat action with Enter when it is the top search result", async () => {
      render(<GlobalCommandPalette />);
      const input = openPalette();
      type(input, "agent");

      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: "Open agent chat" }).getAttribute("aria-selected"),
        ).toBe("true"),
      );
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
      expect(openGeneralChat).toHaveBeenCalledOnce();
      expect(push).not.toHaveBeenCalled();
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("omits the agent chat action on the chat page, where the chat sidebar is hidden", () => {
      mockPathname.mockReturnValue("/chat");
      render(<GlobalCommandPalette />);
      openPalette();

      expect(screen.queryByRole("option", { name: "Open agent chat" })).toBeNull();
      expect(screen.getByRole("option", { name: "Agent" })).toBeTruthy();
      expect(openGeneralChat).not.toHaveBeenCalled();
    });
  });
});

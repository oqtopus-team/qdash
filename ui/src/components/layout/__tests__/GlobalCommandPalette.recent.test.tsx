import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { GlobalCommandPalette } from "@/components/layout/GlobalCommandPalette";
import { expectNoA11yViolations } from "@/test/a11y";
import {
  chipRequests,
  mockChips,
  mockPathname,
  mockProjectId,
  openPalette,
  push,
  resetCommandPaletteDoubles,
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

/** Renders the palette and visits each path in turn, as client-side navigation would. */
function visit(...paths: string[]) {
  mockPathname.mockReturnValue(paths[0]);
  const view = render(<GlobalCommandPalette />);
  for (const path of paths.slice(1)) {
    mockPathname.mockReturnValue(path);
    view.rerender(<GlobalCommandPalette />);
  }
  return view;
}

function recentGroup(): HTMLElement | null {
  return screen.queryByRole("group", { name: "Recent" });
}

function recentLabels(): string[] {
  const group = recentGroup();
  if (!group) return [];
  return within(group)
    .getAllByRole("option")
    .map((option) => option.textContent ?? "");
}

function qubitOption(qubit: string): HTMLElement | null {
  return screen.queryByRole("option", { name: new RegExp(`^Open qubit Q${qubit}\\b`) });
}

describe("GlobalCommandPalette recent pages and qubit jump", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    resetCommandPaletteDoubles();
  });

  describe("recent pages", () => {
    it("lists visited pages most recent first, without the current page", () => {
      visit("/chip/64Qv3/qubit/5", "/executions/exec-1", "/overview", "/inbox");
      openPalette();

      expect(recentLabels()).toEqual([
        "OverviewExplore",
        "Execution exec-1Execution",
        "Qubit Q564Qv3",
        "Clear recent pages",
      ]);
    });

    it("shows no Recent group before any other page is visited", () => {
      visit("/inbox");
      openPalette();
      expect(recentGroup()).toBeNull();
    });

    it("navigates to a recent page, or opens it in a new tab with a modifier", () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      visit("/chip/64Qv3/qubit/5", "/inbox");

      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /Qubit Q5/ }), { metaKey: true });
      expect(open).toHaveBeenCalledWith("/chip/64Qv3/qubit/5", "_blank", "noopener,noreferrer");
      expect(push).not.toHaveBeenCalled();

      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /Qubit Q5/ }));
      expect(push).toHaveBeenCalledWith("/chip/64Qv3/qubit/5");
    });

    it("opens the highlighted recent page in a new tab with Cmd+Enter", async () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      visit("/executions/exec-1", "/inbox");
      const input = openPalette();
      type(input, "exec-1");
      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: /Execution exec-1/ }).getAttribute("aria-selected"),
        ).toBe("true"),
      );

      fireEvent.keyDown(input, { key: "Enter", keyCode: 13, metaKey: true });
      expect(open).toHaveBeenCalledWith("/executions/exec-1", "_blank", "noopener,noreferrer");
    });

    it("filters recent pages with the search text", async () => {
      visit("/chip/64Qv3/qubit/5", "/executions/exec-1", "/inbox");
      type(openPalette(), "exec-1");

      await waitFor(() => expect(screen.queryByRole("option", { name: /Qubit Q5/ })).toBeNull());
      expect(screen.getByRole("option", { name: /Execution exec-1/ })).toBeTruthy();
    });

    it("clears the history and keeps the palette open", () => {
      visit("/overview", "/inbox");
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Clear recent pages" }));

      expect(recentGroup()).toBeNull();
      expect(screen.getByRole("dialog")).toBeTruthy();
      expect(push).not.toHaveBeenCalled();
    });

    it("keeps each project's history apart and does not count a project switch as a visit", () => {
      const view = visit("/chip/64Qv3/qubit/5");
      mockProjectId.mockReturnValue("project-2");
      view.rerender(<GlobalCommandPalette />);
      mockPathname.mockReturnValue("/inbox");
      view.rerender(<GlobalCommandPalette />);

      openPalette();
      expect(recentGroup()).toBeNull();
      fireEvent.keyDown(window, { key: "k", metaKey: true });

      mockProjectId.mockReturnValue("project-1");
      view.rerender(<GlobalCommandPalette />);
      openPalette();
      expect(recentLabels()).toEqual(["Qubit Q564Qv3", "Clear recent pages"]);
    });

    it("records nothing until the project is known", () => {
      mockProjectId.mockReturnValue(null);
      const view = visit("/overview");
      mockProjectId.mockReturnValue("project-1");
      mockPathname.mockReturnValue("/inbox");
      view.rerender(<GlobalCommandPalette />);

      openPalette();
      expect(recentGroup()).toBeNull();
    });

    it("leaves recent pages out of the modes", () => {
      visit("/overview", "/inbox");
      type(openPalette(), ">");
      expect(recentGroup()).toBeNull();
    });
  });

  describe("qubit jump", () => {
    it.each([
      ["q0", "0"],
      ["Q05", "5"],
      ["qubit 12", "12"],
      ["05", "5"],
    ])("opens the qubit typed as %s on the active chip", (search, qubit) => {
      visit("/inbox");
      type(openPalette(), search);

      const option = qubitOption(qubit);
      expect(option?.textContent).toContain("64Qv3");
      fireEvent.click(option as HTMLElement);
      expect(push).toHaveBeenCalledWith(`/chip/64Qv3/qubit/${qubit}`);
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("highlights the qubit first and opens it in a new tab with Ctrl+Enter", async () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      visit("/inbox");
      const input = openPalette();
      type(input, "Q05");
      await waitFor(() => expect(qubitOption("5")?.getAttribute("aria-selected")).toBe("true"));

      fireEvent.keyDown(input, { key: "Enter", keyCode: 13, ctrlKey: true });
      expect(open).toHaveBeenCalledWith("/chip/64Qv3/qubit/5", "_blank", "noopener,noreferrer");
      expect(push).not.toHaveBeenCalled();
    });

    it("uses the chip of the current chip route", () => {
      mockChips.mockReturnValue([{ chip_id: "A" }, { chip_id: "B" }]);
      visit("/chip/B/qubit/3");
      type(openPalette(), "q4");
      fireEvent.click(qubitOption("4") as HTMLElement);
      expect(push).toHaveBeenCalledWith("/chip/B/qubit/4");
    });

    it("uses the chip in the URL on a page with a scope", () => {
      mockChips.mockReturnValue([{ chip_id: "A" }, { chip_id: "B" }]);
      window.history.replaceState({}, "", "/metrics?chip=B");
      visit("/metrics");
      type(openPalette(), "q1");
      expect(qubitOption("1")?.textContent).toContain("B");
    });

    it("falls back to the newest active chip on other pages", () => {
      mockChips.mockReturnValue([
        { chip_id: "old", installed_at: "2024-01-01T00:00:00Z" },
        { chip_id: "new", installed_at: "2025-01-01T00:00:00Z" },
        { chip_id: "retired", installed_at: "2026-01-01T00:00:00Z", activity_status: "inactive" },
      ]);
      visit("/overview");
      type(openPalette(), "q2");
      expect(qubitOption("2")?.textContent).toContain("new");
    });

    it("offers nothing when the project has no chip", () => {
      mockChips.mockReturnValue([]);
      visit("/inbox");
      type(openPalette(), "q5");
      expect(screen.queryByRole("group", { name: "Jump to qubit" })).toBeNull();
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("offers nothing for a qubit the chip does not have", () => {
      mockChips.mockReturnValue([{ chip_id: "16Q", qubit_count: 16 }]);
      visit("/inbox");
      const input = openPalette();
      type(input, "q16");
      expect(qubitOption("16")).toBeNull();
      type(input, "q15");
      expect(qubitOption("15")).toBeTruthy();
    });

    it("asks for the chip list only while the search reads as a qubit", () => {
      visit("/inbox");
      const input = openPalette();
      type(input, "Overview");
      expect(chipRequests).not.toHaveBeenCalled();
      type(input, "q1");
      expect(chipRequests).toHaveBeenCalled();
    });

    it("has no accessibility violations with recent pages and a qubit jump shown", async () => {
      visit("/chip/64Qv3/qubit/5", "/inbox");
      type(openPalette(), "q5");
      expect(qubitOption("5")).toBeTruthy();
      expect(screen.getByRole("option", { name: /Qubit Q5/ })).toBeTruthy();
      await expectNoA11yViolations();
    });
  });
});

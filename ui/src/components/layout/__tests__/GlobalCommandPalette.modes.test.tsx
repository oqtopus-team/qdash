import { act, cleanup, fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { GlobalCommandPalette } from "@/components/layout/GlobalCommandPalette";
import { AVAILABLE_THEMES } from "@/constants/themes";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";
import {
  chip,
  chipRequests,
  dashboardRequests,
  executionRequests,
  flowRequests,
  forumRequests,
  knowledgeRequests,
  mockCanEdit,
  mockForumPosts,
  mockProjects,
  openGeneralChat,
  openPalette,
  resetCommandPaletteDoubles,
  sessionRequests,
  setTheme,
  switchProject,
  taskInfoRequests,
  type,
} from "./commandPaletteTestUtils";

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

/**
 * Render the palette at `url`. Page context commands read `window.location` as well as the
 * router, so the browser URL moves with it.
 */
function renderPalette(url = "/inbox") {
  window.history.replaceState({}, "", url);
  return renderWithRouter(<GlobalCommandPalette />, { url });
}

describe("GlobalCommandPalette modes and scopes", () => {
  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.useRealTimers();
    resetCommandPaletteDoubles();
  });

  describe("opening in a new tab", () => {
    it.each([
      ["Cmd+Enter", { metaKey: true }],
      ["Ctrl+Enter", { ctrlKey: true }],
    ])("opens the selected page in a new tab with %s", async (_label, modifier) => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      const { navigate } = renderPalette();
      const input = openPalette();
      type(input, "Settings");
      await waitFor(() =>
        expect(screen.getByRole("option", { name: "Settings" }).getAttribute("aria-selected")).toBe(
          "true",
        ),
      );

      fireEvent.keyDown(input, { key: "Enter", keyCode: 13, ...modifier });

      expect(open).toHaveBeenCalledWith("/settings", "_blank", "noopener,noreferrer");
      expect(navigate).not.toHaveBeenCalled();
      expect(screen.queryByRole("dialog")).toBeNull();
      open.mockRestore();
    });

    it("opens a page in a new tab on a modifier click and navigates on a plain click", () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      const { navigate } = renderPalette();
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Overview" }), {
        ctrlKey: true,
      });
      expect(open).toHaveBeenCalledWith("/overview", "_blank", "noopener,noreferrer");

      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Overview" }));
      expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/overview" }));
      expect(open).toHaveBeenCalledOnce();
      open.mockRestore();
    });

    it("runs an action normally when Cmd+Enter selects something that is not a link", async () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      renderPalette();
      const input = openPalette();
      type(input, "agent");
      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: "Open agent chat" }).getAttribute("aria-selected"),
        ).toBe("true"),
      );
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13, metaKey: true });
      expect(openGeneralChat).toHaveBeenCalledOnce();
      expect(open).not.toHaveBeenCalled();
      open.mockRestore();
    });

    it("does not carry the modifier of an action into the next navigation", async () => {
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      const { navigate } = renderPalette();
      const input = openPalette();
      type(input, "agent");
      await waitFor(() =>
        expect(
          screen.getByRole("option", { name: "Open agent chat" }).getAttribute("aria-selected"),
        ).toBe("true"),
      );
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13, ctrlKey: true });
      expect(screen.queryByRole("dialog")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: "Open navigation search" }));
      fireEvent.click(screen.getByRole("option", { name: "Overview" }));
      expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/overview" }));

      // A Cmd+click on a drill-down command keeps the palette open; Enter afterwards navigates.
      const reopened = openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Change theme…" }), { metaKey: true });
      fireEvent.keyDown(reopened, { key: "Backspace" });
      type(reopened, "Settings");
      await waitFor(() =>
        expect(screen.getByRole("option", { name: "Settings" }).getAttribute("aria-selected")).toBe(
          "true",
        ),
      );
      fireEvent.keyDown(reopened, { key: "Enter", keyCode: 13 });
      expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/settings" }));
      expect(open).not.toHaveBeenCalled();
      open.mockRestore();
    });
  });

  describe("modes", () => {
    it("opens in command mode with Cmd+Shift+K and Ctrl+Shift+K", () => {
      renderPalette();
      openPalette({ metaKey: true, shiftKey: true });

      expect(chip("> Commands")).toBeTruthy();
      expect(screen.getByRole("option", { name: /Create new thread/ })).toBeTruthy();
      expect(screen.getByRole("option", { name: "Change theme…" })).toBeTruthy();
      expect(screen.queryByRole("option", { name: "Overview" })).toBeNull();

      fireEvent.keyDown(window, { key: "K", ctrlKey: true, shiftKey: true });
      expect(chip("> Commands")).toBeTruthy();
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("turns a prefix typed into an empty input into a mode chip and keeps the text clean", () => {
      renderPalette();
      const input = openPalette();
      type(input, ">");

      expect(chip("> Commands")).toBeTruthy();
      expect(input.value).toBe("");
      expect(screen.queryByRole("option", { name: "Overview" })).toBeNull();

      // Inside a mode the prefix characters are ordinary search text.
      type(input, "/");
      expect(input.value).toBe("/");
      expect(chip("/ Files")).toBeNull();
    });

    it("treats a prefix as text once the input has other text", () => {
      renderPalette();
      const input = openPalette();
      type(input, "a");
      type(input, "a>");
      expect(chip("> Commands")).toBeNull();
      expect(input.value).toBe("a>");
    });

    it("enters the mode of a pasted query that starts with a prefix", async () => {
      renderPalette();
      const input = openPalette();
      type(input, ">theme");

      expect(chip("> Commands")).toBeTruthy();
      expect(input.value).toBe("theme");
      // The rest of the paste is the search text inside command mode: no pages, and the theme
      // command still matches.
      await waitFor(() => expect(screen.queryByRole("option", { name: "Open inbox" })).toBeNull());
      expect(screen.getByRole("option", { name: "Change theme…" })).toBeTruthy();
      expect(screen.queryByRole("option", { name: "Overview" })).toBeNull();
    });

    it.each(["foo/bar", "t1#1", "a@b", "why?"])(
      "keeps the punctuation in the ordinary query %s as text",
      (query) => {
        renderPalette();
        const input = openPalette();
        type(input, query);

        expect(input.value).toBe(query);
        expect(screen.queryByRole("button", { name: /^Remove .* scope$/ })).toBeNull();
      },
    );

    it("enters a mode from inside a page scope and keeps the page chip", () => {
      renderPalette("/overview");
      const input = openPalette();
      type(input, "/");

      expect(chip("Overview")).toBeTruthy();
      expect(chip("/ Files")).toBeTruthy();
      expect(screen.queryByRole("option", { name: /ZX90 Gate Fidelity/ })).toBeNull();
      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("/ Files")).toBeNull();
      expect(screen.getByRole("option", { name: /ZX90 Gate Fidelity/ })).toBeTruthy();
    });

    it("searches workflows, tasks, knowledge, and dashboards in / mode", () => {
      mockCanEdit.mockReturnValue(true);
      const { navigate } = renderPalette();
      type(openPalette(), "/");

      expect(chip("/ Files")).toBeTruthy();
      fireEvent.click(screen.getByRole("option", { name: /daily cal/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/workflow/daily%20cal" }),
      );

      type(openPalette(), "/");
      fireEvent.click(screen.getByRole("option", { name: /CheckRabi/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/tasks?backend=qubex&task=CheckRabi" }),
      );

      type(openPalette(), "/");
      fireEvent.click(screen.getByRole("option", { name: /CheckT1/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/knowledge/CheckT1" }),
      );

      type(openPalette(), "/");
      fireEvent.click(screen.getByRole("option", { name: /Fridge health/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/dashboards/dash%2F1" }),
      );
    });

    it("leaves workflows and task definitions out of / mode for viewers", () => {
      renderPalette();
      type(openPalette(), "/");

      expect(flowRequests).toHaveBeenLastCalledWith(false);
      expect(screen.queryByRole("option", { name: /daily cal/ })).toBeNull();
      expect(screen.queryByRole("option", { name: /CheckRabi/ })).toBeNull();
      expect(screen.getByRole("option", { name: /CheckT1/ })).toBeTruthy();
      expect(screen.getByRole("option", { name: /Fridge health/ })).toBeTruthy();
    });

    it("finds forum threads, calibration sessions, and executions in # mode", () => {
      const { navigate } = renderPalette();
      type(openPalette(), "#");

      expect(chip("# Items")).toBeTruthy();
      expect(forumRequests).toHaveBeenLastCalledWith({
        status: "all",
        limit: 20,
        q: undefined,
      });
      expect(sessionRequests).toHaveBeenLastCalledWith({ limit: 20 });
      // Without a chip in the URL, executions come from the first chip.
      expect(executionRequests).toHaveBeenLastCalledWith({ chip_id: "64Qv3", limit: 20 }, true);

      fireEvent.click(screen.getByRole("option", { name: /#42 Readout drift/ }));
      expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/forum/post-1" }));

      type(openPalette(), "#");
      fireEvent.click(screen.getByRole("option", { name: /Retune Q3/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/calibration-sessions/session-1" }),
      );

      type(openPalette(), "#");
      fireEvent.click(screen.getByRole("option", { name: /Morning run/ }));
      expect(navigate).toHaveBeenLastCalledWith(
        expect.objectContaining({ href: "/executions/exec-1" }),
      );
    });

    it("lists executions of the chip in the URL without asking for the chip list", () => {
      renderPalette("/inbox?chip=chip-9");
      type(openPalette(), "#");

      expect(chipRequests).toHaveBeenLastCalledWith(false);
      expect(executionRequests).toHaveBeenLastCalledWith({ chip_id: "chip-9", limit: 20 }, true);
    });

    it("debounces the forum search before asking the server", () => {
      renderPalette();
      const input = openPalette();
      type(input, "#");
      vi.useFakeTimers();

      type(input, "drift");
      expect(forumRequests).not.toHaveBeenCalledWith(expect.objectContaining({ q: "drift" }));
      act(() => vi.advanceTimersByTime(199));
      expect(forumRequests).not.toHaveBeenCalledWith(expect.objectContaining({ q: "drift" }));
      act(() => vi.advanceTimersByTime(1));
      expect(forumRequests).toHaveBeenLastCalledWith({
        status: "all",
        limit: 20,
        q: "drift",
      });
    });

    it("keeps a thread the server matched by its body across cached queries", () => {
      renderPalette();
      const input = openPalette();
      type(input, "#");
      vi.useFakeTimers();
      const thread = () => screen.queryByRole("option", { name: /#42 Readout drift/ });
      // The server finds the thread by words that appear only in its body.
      const bodyMatch = {
        id: "post-1",
        number: 42,
        title: "Readout drift",
        content: "Seen after the alpha and beta cooldowns",
        category: "question",
        status: "open",
      };
      mockForumPosts.mockImplementation((query) =>
        !query || query === "alpha" || query === "beta" ? [bodyMatch] : [],
      );

      // Neither query appears in the thread's title, so only the server match keeps it.
      for (const query of ["alpha", "beta", "alpha"]) {
        type(input, query);
        act(() => vi.advanceTimersByTime(200));
        expect(forumRequests).toHaveBeenLastCalledWith(expect.objectContaining({ q: query }));
        expect(thread(), `thread visible for "${query}"`).toBeTruthy();
      }
    });

    it("switches projects in @ mode and marks the current one", () => {
      const { navigate } = renderPalette();
      const input = openPalette();
      type(input, "@");

      expect(chip("@ Projects")).toBeTruthy();
      const current = screen.getByRole("option", { name: /Current lab/ });
      expect(current.getAttribute("aria-disabled")).toBe("true");
      expect(current.textContent).toContain("Current");

      type(input, "Calibration lab");
      fireEvent.keyDown(input, { key: "Enter", keyCode: 13 });
      expect(switchProject).toHaveBeenCalledWith("project-2");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(navigate).not.toHaveBeenCalled();
    });

    it("explains that there is nothing to switch to with a single project", () => {
      mockProjects.mockReturnValue([{ project_id: "project-1", name: "Current lab" }]);
      renderPalette();
      openPalette();
      expect(screen.queryByRole("option", { name: "Switch project…" })).toBeNull();

      type(screen.getByRole("combobox"), "@");
      expect(screen.queryAllByRole("option")).toHaveLength(0);
      expect(screen.getByText(/You belong to one project/)).toBeTruthy();
    });

    it("opens the project switcher from Switch project…", () => {
      renderPalette();
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Switch project…" }));

      expect(screen.getByRole("dialog")).toBeTruthy();
      expect(chip("@ Projects")).toBeTruthy();
      fireEvent.click(screen.getByRole("option", { name: /Calibration lab/ }));
      expect(switchProject).toHaveBeenCalledWith("project-2");
    });

    it("lists the modes in ? mode and switches to the chosen one", () => {
      renderPalette();
      type(openPalette(), "?");

      expect(chip("? Modes")).toBeTruthy();
      expect(screen.getAllByRole("option").map((option) => option.textContent)).toEqual([
        expect.stringContaining("Commands"),
        expect.stringContaining("Files"),
        expect.stringContaining("Items"),
        expect.stringContaining("Projects"),
      ]);

      fireEvent.click(screen.getByRole("option", { name: /Files/ }));
      expect(chip("? Modes")).toBeNull();
      expect(chip("/ Files")).toBeTruthy();
      expect(screen.getByRole("option", { name: /CheckT1/ })).toBeTruthy();
    });

    it("drills down into the theme list and marks the current theme", () => {
      renderPalette();
      const input = openPalette();
      fireEvent.click(screen.getByRole("option", { name: "Change theme…" }));

      expect(chip("Theme")).toBeTruthy();
      expect(screen.getAllByRole("option")).toHaveLength(AVAILABLE_THEMES.length);
      expect(screen.getByRole("option", { name: /Use light theme/ }).textContent).toContain(
        "light",
      );
      expect(screen.getByLabelText("Current theme")).toBeTruthy();

      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("Theme")).toBeNull();
      expect(screen.getByRole("option", { name: "Change theme…" })).toBeTruthy();

      fireEvent.click(screen.getByRole("option", { name: "Change theme…" }));
      fireEvent.click(screen.getByRole("option", { name: "Use dark theme" }));
      expect(setTheme).toHaveBeenCalledWith("dark");
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("fetches nothing on demand while the palette is closed or the mode does not need it", () => {
      mockCanEdit.mockReturnValue(true);
      renderPalette();
      const requests = [
        taskInfoRequests,
        flowRequests,
        knowledgeRequests,
        dashboardRequests,
        forumRequests,
        sessionRequests,
        chipRequests,
        executionRequests,
      ];
      for (const request of requests) expect(request).not.toHaveBeenCalled();

      const input = openPalette();
      type(input, ">");
      for (const request of requests) expect(request).not.toHaveBeenCalled();

      fireEvent.keyDown(input, { key: "Backspace" });
      type(input, "/");
      expect(flowRequests).toHaveBeenCalled();
      expect(forumRequests).not.toHaveBeenCalled();
      expect(executionRequests).not.toHaveBeenCalled();
    });

    it("has no accessibility violations with scope chips shown", async () => {
      renderPalette("/tasks");
      type(openPalette(), ">");

      expect(chip("Tasks")).toBeTruthy();
      expect(chip("> Commands")).toBeTruthy();
      await expectNoA11yViolations();
    });
  });

  describe("page scope", () => {
    it.each([
      ["/tasks", "Tasks", /CheckRabi/],
      ["/overview", "Overview", /ZX90 Gate Fidelity/],
      ["/metrics", "Metrics", /ZX90 Gate Fidelity/],
    ])("activates the %s scope and lists its items first", (path, label, firstItem) => {
      renderPalette(path);
      openPalette();

      expect(chip(label)).toBeTruthy();
      expect(screen.getByRole("option", { name: firstItem })).toBeTruthy();
      expect(screen.getAllByRole("option")[0].textContent).not.toContain("Create new");
    });

    it("does not apply the page scope when opened in command mode", () => {
      renderPalette("/tasks");
      openPalette({ ctrlKey: true, shiftKey: true });

      expect(chip("Tasks")).toBeNull();
      expect(taskInfoRequests).not.toHaveBeenCalled();
    });

    it("removes one scope per Backspace in an empty input", () => {
      renderPalette("/tasks");
      const input = openPalette();
      type(input, "?");
      fireEvent.click(screen.getByRole("option", { name: /Commands/ }));
      fireEvent.click(screen.getByRole("option", { name: "Change theme…" }));
      expect(chip("Theme")).toBeTruthy();

      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("Theme")).toBeNull();
      expect(chip("> Commands")).toBeTruthy();

      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("> Commands")).toBeNull();
      expect(chip("Tasks")).toBeTruthy();

      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("Tasks")).toBeNull();
      expect(screen.queryByRole("option", { name: /CheckRabi/ })).toBeNull();
      expect(screen.getByRole("option", { name: "Overview" })).toBeTruthy();
      expect(screen.getByRole("dialog")).toBeTruthy();
    });

    it("keeps the scope while Backspace edits search text", () => {
      renderPalette("/tasks");
      const input = openPalette();
      type(input, "Rabi");
      fireEvent.keyDown(input, { key: "Backspace" });
      expect(chip("Tasks")).toBeTruthy();
    });

    it.each([
      ["Cmd+Backspace", { metaKey: true }],
      ["Ctrl+Backspace", { ctrlKey: true }],
    ])("clears every scope and the search text with %s", (_label, modifier) => {
      renderPalette("/metrics");
      const input = openPalette();
      type(input, "@");
      type(input, "lab");

      fireEvent.keyDown(input, { key: "Backspace", ...modifier });

      expect(chip("Metrics")).toBeNull();
      expect(chip("@ Projects")).toBeNull();
      expect(input.value).toBe("");
      expect(screen.getByRole("option", { name: "Overview" })).toBeTruthy();
    });

    it("removes a scope with its chip button and keeps focus in the input", () => {
      renderPalette("/overview");
      const input = openPalette();
      fireEvent.click(chip("Overview") as HTMLElement);

      expect(chip("Overview")).toBeNull();
      expect(screen.queryByRole("option", { name: /ZX90 Gate Fidelity/ })).toBeNull();
      expect(document.activeElement).toBe(input);
    });

    it("jumps to the selected overview metric", async () => {
      const target = document.createElement("div");
      target.id = "overview-coupling-metric-zx90_gate_fidelity";
      const scrollIntoView = vi.fn();
      Object.defineProperty(target, "scrollIntoView", {
        value: scrollIntoView,
      });
      document.body.appendChild(target);

      renderPalette("/overview");
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /ZX90 Gate Fidelity.*Coupling/ }));

      await waitFor(() => {
        expect(scrollIntoView).toHaveBeenCalledWith({
          behavior: "smooth",
          block: "start",
        });
      });
      expect(screen.queryByRole("dialog")).toBeNull();
      target.remove();
    });

    it("switches the selected metric on the metrics page", () => {
      const { navigate } = renderPalette("/metrics?project=project-1&chip=chip-1");
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /ZX90 Gate Fidelity.*Coupling/ }));

      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({
          href: "/metrics?project=project-1&chip=chip-1&type=coupling&metric=zx90_gate_fidelity",
        }),
      );
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("opens the selected task workbench using the configured default backend", () => {
      const { navigate } = renderPalette("/tasks");
      openPalette();
      fireEvent.click(screen.getByRole("option", { name: /CheckRabi.*qubit/i }));

      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({ href: "/tasks?backend=qubex&task=CheckRabi" }),
      );
      expect(screen.queryByRole("dialog")).toBeNull();
    });

    it("uses the active URL backend and preserves project and chip while clearing old execution state", () => {
      const { navigate } = renderPalette(
        "/tasks?project=project-1&chip=chip-1&backend=custom&task=CheckT1&execution=old-run&executionChip=old-chip&executionTarget=0",
      );
      expect(taskInfoRequests).not.toHaveBeenCalled();
      openPalette();
      expect(taskInfoRequests).toHaveBeenLastCalledWith({ backend: "custom" }, true);
      fireEvent.click(screen.getByRole("option", { name: /CheckRabi.*qubit/i }));
      expect(navigate).toHaveBeenCalledWith(
        expect.objectContaining({
          href: "/tasks?project=project-1&chip=chip-1&backend=custom&task=CheckRabi",
        }),
      );
    });

    it("updates task commands when the backend in the URL changes", async () => {
      const { setUrl } = renderPalette("/tasks?backend=first");
      openPalette();
      expect(taskInfoRequests).toHaveBeenLastCalledWith({ backend: "first" }, true);
      await setUrl("/tasks?backend=second");
      expect(taskInfoRequests).toHaveBeenLastCalledWith({ backend: "second" }, true);
    });
  });
});

import { HotkeysProvider } from "@tanstack/react-hotkeys";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, screen } from "@testing-library/react";
import { type ReactNode, useCallback, useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { GlobalKeyboardShortcuts } from "@/components/layout/GlobalKeyboardShortcuts";
import { BrowseTable } from "@/features/task-results/browse/BrowseTable";
import { useEscapeLayer } from "@/hooks/useFullscreenPanel";
import { appHotkeys } from "@/lib/appHotkeys";
import type { TaskResultListItem } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";
import { renderWithRouter } from "@/test/router";

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ projectId: "project-a", canEdit: true }),
  useProjectOptional: () => ({ browseProjectId: "project-a" }),
}));
vi.mock("@/contexts/SidebarContext", () => ({
  useSidebar: () => ({ toggleSidebar: () => undefined }),
}));

const ROW = 56;
/** The rows' share of the 600 px a table without a layout is taken to have. */
const VIEWPORT = 600;
const HALF_PAGE = 5;

const allItems = Array.from({ length: 100 }, (_, index): TaskResultListItem => ({
  task_id: `task-${index}`,
  task_name: "CheckRabi",
  qid: String(index),
  chip_id: "64Q",
  status: "completed",
  execution_id: "20261031-000",
  username: "admin",
  message: "",
  figure_count: 0,
  start_at: "2026-10-31T10:00:00Z",
  elapsed_time: "0:00:12",
}));

const onSelect = vi.fn();

/** The table beside a text field and a preview that closes on Escape as the real one does. */
function Page({ items = allItems }: { items?: TaskResultListItem[] }) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const close = useCallback(() => setSelected(null), []);
  useEscapeLayer(selected !== null, close);
  return (
    <>
      <GlobalKeyboardShortcuts />
      <section aria-label="Results">
        <input aria-label="Filter" />
        <button type="button">Status</button>
        <BrowseTable
          items={items}
          scopeKey="scope"
          scrollRef={scrollRef}
          selectedTaskId={selected}
          onSelect={(taskId) => {
            onSelect(taskId);
            setSelected(taskId);
          }}
          onScroll={() => undefined}
          onPreviewOpenChange={() => undefined}
          sortOrder="desc"
          onSortOrderChange={() => undefined}
        />
      </section>
      {selected && (
        <aside aria-label="Preview">
          {selected}
          <button type="button">In preview</button>
        </aside>
      )}
    </>
  );
}

function setup(items = allItems) {
  const client = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <HotkeysProvider appHotkeys={appHotkeys}>
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    </HotkeysProvider>
  );
  return renderWithRouter(<Page items={items} />, { url: "/task-results", wrapper });
}

/** Press and release a key where the focus is; false when its default action was prevented. */
function press(key: string, init: KeyboardEventInit = {}): boolean {
  const target = document.activeElement ?? document.body;
  const proceeds = fireEvent.keyDown(target, { key, ...init });
  fireEvent.keyUp(target, { key, ...init });
  // happy-dom reports no scroll for a changed scrollTop.
  fireEvent.scroll(scroller());
  return proceeds;
}
const ctrl = (key: string) => press(key, { ctrlKey: true });
const times = (count: number, run: () => void) => Array.from({ length: count }, run);

function scroller(): HTMLElement {
  const element = screen.getByRole("table").parentElement;
  if (!element) throw new Error("The table has no scroll container");
  return element;
}
const active = () => document.querySelector<HTMLElement>("[data-active]")?.dataset.taskId ?? null;
const preview = () => screen.queryByRole("complementary", { name: "Preview" });

beforeEach(() => {
  vi.useFakeTimers();
  onSelect.mockClear();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("moving the cursor", () => {
  it.each([
    ["j", "k"],
    ["ArrowDown", "ArrowUp"],
  ])("moves one row with %s and %s, within the list", (down, up) => {
    setup();
    expect(active()).toBeNull();
    expect(press(down)).toBe(false);
    expect(active()).toBe("task-0");
    press(down);
    press(down);
    expect(active()).toBe("task-2");
    times(5, () => press(up));
    expect(active()).toBe("task-0");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("scrolls only as far as the row needs to be in view", () => {
    setup();
    times(10, () => press("j"));
    expect(scroller().scrollTop).toBe(0);
    press("j");
    expect(active()).toBe("task-10");
    expect(scroller().scrollTop).toBe(11 * ROW - VIEWPORT);
    times(10, () => press("k"));
    expect(active()).toBe("task-0");
    expect(scroller().scrollTop).toBe(0);
  });

  it("starts at the first row in view", () => {
    setup();
    scroller().scrollTop = 40 * ROW + 10;
    fireEvent.scroll(scroller());
    press("j");
    expect(active()).toBe("task-41");
    expect(scroller().scrollTop).toBe(40 * ROW + 10);
  });

  it.each([
    ["Ctrl+d and Ctrl+u", () => ctrl("d"), () => ctrl("u")],
    ["PageDown and PageUp", () => press("PageDown"), () => press("PageUp")],
  ])("moves and scrolls half a page with %s", (_label, down, up) => {
    setup();
    press("j");
    expect(down()).toBe(false);
    expect(active()).toBe(`task-${HALF_PAGE}`);
    expect(scroller().scrollTop).toBe(HALF_PAGE * ROW);
    down();
    expect(up()).toBe(false);
    expect(active()).toBe(`task-${HALF_PAGE}`);
    expect(scroller().scrollTop).toBe(HALF_PAGE * ROW);
    times(3, up);
    expect(active()).toBe("task-0");
    expect(scroller().scrollTop).toBe(0);
  });

  it.each([
    ["G and g g", () => press("G", { shiftKey: true }), () => times(2, () => press("g"))],
    ["End and Home", () => press("End"), () => press("Home")],
  ])("jumps to both ends with %s", (_label, last, first) => {
    setup();
    last();
    expect(active()).toBe("task-99");
    expect(scroller().scrollTop).toBe(100 * ROW - VIEWPORT);
    first();
    expect(active()).toBe("task-0");
    expect(scroller().scrollTop).toBe(0);
  });

  it("stays on its result when rows are added above", () => {
    const { rerender } = setup();
    times(3, () => press("j"));
    rerender(<Page items={[{ ...allItems[0], task_id: "new" }, ...allItems]} />);
    expect(active()).toBe("task-2");
    press("j");
    expect(active()).toBe("task-3");
  });
});

describe("g chords", () => {
  it("leaves the navigation chords working and does not run o within one", () => {
    const { navigate } = setup();
    press("j");
    press("g");
    press("o");
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/overview" }));
    expect(onSelect).not.toHaveBeenCalled();
    press("g");
    press("h");
    expect(navigate).toHaveBeenLastCalledWith(expect.objectContaining({ href: "/home" }));
  });

  it("needs the second g soon, and does not leave a chord pending after it", () => {
    const { navigate } = setup();
    times(3, () => press("j"));
    press("g");
    act(() => vi.advanceTimersByTime(600));
    press("g");
    expect(active()).toBe("task-2");
    press("g");
    expect(active()).toBe("task-0");
    press("h");
    expect(navigate).not.toHaveBeenCalled();
  });
});

describe("the preview", () => {
  it.each(["Enter", "o"])("opens for the active row with %s and then follows it", (key) => {
    setup();
    press(key);
    expect(onSelect).not.toHaveBeenCalled();
    press("j");
    press(key);
    expect(preview()).toHaveTextContent("task-0");
    press("j");
    expect(preview()).toHaveTextContent("task-1");
    press("k");
    expect(preview()).toHaveTextContent("task-0");
    ctrl("d");
    expect(preview()).toHaveTextContent(`task-${HALF_PAGE}`);
    press("G", { shiftKey: true });
    expect(preview()).toHaveTextContent("task-99");
  });

  it("closes with the first Escape and clears the cursor with the second", () => {
    setup();
    press("j");
    press("o");
    press("Escape");
    expect(preview()).toBeNull();
    expect(active()).toBe("task-0");
    press("Escape");
    expect(active()).toBeNull();
  });

  it("moves on from a row opened with the pointer, whose button gives up Enter", () => {
    setup();
    const button = screen.getByRole("button", { name: "Preview CheckRabi task result for 3" });
    button.focus();
    fireEvent.click(button);
    expect(active()).toBe("task-3");
    press("Escape");
    press("j");
    expect(button).not.toHaveFocus();
    press("Enter");
    expect(preview()).toHaveTextContent("task-4");
  });

  it("keeps the scrolling keys while focus is inside it", () => {
    setup();
    press("j");
    press("o");
    screen.getByRole("button", { name: "In preview" }).focus();
    for (const key of ["ArrowDown", "PageDown", "End"]) expect(press(key)).toBe(true);
    expect(active()).toBe("task-0");
    press("j");
    expect(preview()).toHaveTextContent("task-1");
  });
});

describe("keys that belong to something else", () => {
  const keys = ["j", "k", "o", "g", "G", "ArrowDown", "PageDown", "Home", "Enter"];

  it("are left to a text field", () => {
    setup();
    press("j");
    screen.getByLabelText("Filter").focus();
    for (const key of keys) expect(press(key)).toBe(true);
    expect(ctrl("d")).toBe(true);
    expect(ctrl("u")).toBe(true);
    expect(active()).toBe("task-0");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it.each(["dialog", "listbox"])("are left to an open %s", (role) => {
    setup();
    const overlay = document.createElement("div");
    overlay.setAttribute("role", role);
    document.body.append(overlay);
    for (const key of keys) press(key);
    ctrl("d");
    expect(active()).toBeNull();
    overlay.remove();
  });

  it("are ignored with Meta or Alt", () => {
    setup();
    for (const modifier of [{ metaKey: true }, { altKey: true }]) {
      for (const key of keys) press(key, modifier);
    }
    press("j", { ctrlKey: true });
    expect(active()).toBeNull();
  });

  it("leave Enter to a focused button", () => {
    setup();
    press("j");
    screen.getByRole("button", { name: "Status" }).focus();
    expect(press("Enter")).toBe(true);
    expect(onSelect).not.toHaveBeenCalled();
  });
});

describe("the enlarged figure", () => {
  /** Rows 0, 2 and 99 have several figures, row 3 has one, and the others none. */
  const counts: Record<number, number> = { 0: 3, 2: 2, 3: 1, 99: 2 };
  const items = allItems.map((item, index) => ({ ...item, figure_count: counts[index] ?? 0 }));
  const figure = () => screen.queryByTestId("figure-hover-preview");
  const shown = () => /\d \/ \d$/.exec(figure()?.textContent ?? "")?.[0];
  const thumbnails = (index: number) =>
    screen.getAllByRole("button", {
      name: new RegExp(`^Figure \\d+ of \\d+, CheckRabi for ${index}$`),
    });

  it("opens and closes with Space for the active row", () => {
    setup(items);
    press("j");
    expect(press(" ")).toBe(false);
    expect(shown()).toBe("1 / 3");
    expect(press(" ")).toBe(false);
    expect(figure()).toBeNull();
    expect(active()).toBe("task-0");
    expect(onSelect).not.toHaveBeenCalled();
  });

  it("starts at the first row in view without a cursor", () => {
    setup(items);
    press(" ");
    expect(active()).toBe("task-0");
    expect(shown()).toBe("1 / 3");
  });

  it("does not open for a row without figures, nor scroll the page", () => {
    setup(items);
    times(2, () => press("j"));
    expect(press(" ")).toBe(false);
    expect(figure()).toBeNull();
  });

  it("ignores a held key except to keep the page from scrolling", () => {
    setup(items);
    press("j");
    fireEvent.keyDown(document.body, { key: " " });
    expect(fireEvent.keyDown(document.body, { key: " ", repeat: true })).toBe(false);
    expect(shown()).toBe("1 / 3");
  });

  it("follows the cursor and closes on a row without figures", () => {
    setup(items);
    times(3, () => press("j"));
    press(" ");
    press("l");
    expect(shown()).toBe("2 / 2");
    press("ArrowDown");
    expect(active()).toBe("task-3");
    expect(shown()).toBe("1 / 1");
    press("k");
    expect(shown()).toBe("1 / 2");
    press("k");
    expect(active()).toBe("task-1");
    expect(figure()).toBeNull();
    press("k");
    expect(figure()).toBeNull();
  });

  it("follows a jump to a row that is not rendered yet", () => {
    setup(items);
    press("j");
    press(" ");
    press("G", { shiftKey: true });
    expect(active()).toBe("task-99");
    expect(shown()).toBe("1 / 2");
  });

  it.each([
    ["l", "h"],
    ["ArrowRight", "ArrowLeft"],
  ])("steps through the figures with %s and %s, within the row", (next, previous) => {
    setup(items);
    press("j");
    press(" ");
    expect(press(next)).toBe(false);
    expect(shown()).toBe("2 / 3");
    times(3, () => press(next));
    expect(shown()).toBe("3 / 3");
    press("j");
    press("k");
    press(" ");
    press(next);
    expect(press(previous)).toBe(false);
    times(2, () => press(previous));
    expect(shown()).toBe("1 / 3");
  });

  it("leaves the arrows to the table without other figures to show", () => {
    setup(items);
    times(4, () => press("j"));
    for (const key of ["ArrowLeft", "ArrowRight"]) expect(press(key)).toBe(true);
    press(" ");
    expect(shown()).toBe("1 / 1");
    for (const key of ["ArrowLeft", "ArrowRight"]) expect(press(key)).toBe(true);
  });

  it("keeps g h for navigation", () => {
    const { navigate } = setup(items);
    press("j");
    press(" ");
    press("l");
    press("g");
    press("h");
    expect(navigate).toHaveBeenCalledWith(expect.objectContaining({ href: "/home" }));
    expect(shown()).toBe("2 / 3");
  });

  it("steps from a figure under the pointer, which the cursor dismisses", () => {
    setup(items);
    fireEvent.mouseEnter(thumbnails(0)[0]);
    press("l");
    expect(shown()).toBe("2 / 3");
    press("j");
    expect(figure()).toBeNull();
  });

  it("is not taken over by rows that pass under the pointer", () => {
    setup(items);
    press("j");
    press(" ");
    fireEvent.mouseEnter(thumbnails(2)[1]);
    fireEvent.mouseLeave(thumbnails(2)[1]);
    fireEvent.mouseLeave(thumbnails(0)[0]);
    expect(shown()).toBe("1 / 3");
  });

  it("closes when its row is scrolled away, and Space brings the row back", () => {
    setup(items);
    press("j");
    press(" ");
    scroller().scrollTop = 30 * ROW;
    fireEvent.scroll(scroller());
    expect(figure()).toBeNull();
    press(" ");
    expect(scroller().scrollTop).toBe(0);
    expect(shown()).toBe("1 / 3");
  });

  it("closes once the bottom edge hides its row, the header's height included", () => {
    setup(items);
    const header = document.querySelector("thead");
    if (!header) throw new Error("The table has no header");
    vi.spyOn(header, "offsetHeight", "get").mockReturnValue(36);
    press("G", { shiftKey: true });
    press(" ");
    const scrollTo = (scrollTop: number) => {
      scroller().scrollTop = scrollTop;
      fireEvent.scroll(scroller());
    };
    const lastTop = 99 * ROW;
    scrollTo(lastTop - (VIEWPORT - 36) + 1);
    expect(shown()).toBe("1 / 2");
    scrollTo(lastTop - (VIEWPORT - 36));
    expect(figure()).toBeNull();
  });

  it.each(["Enter", "o"])("gives way to the preview with %s", (key) => {
    setup(items);
    press("j");
    press(" ");
    press(key);
    expect(figure()).toBeNull();
    expect(preview()).toHaveTextContent("task-0");
  });

  it("closes with Escape before the preview and the cursor", () => {
    setup(items);
    press("j");
    press("o");
    press(" ");
    press("Escape");
    expect(figure()).toBeNull();
    expect(preview()).toHaveTextContent("task-0");
    press("Escape");
    expect(preview()).toBeNull();
    expect(active()).toBe("task-0");
    press("Escape");
    expect(active()).toBeNull();
  });

  it("leaves Space to a focused control and to the preview", () => {
    setup(items);
    press("j");
    press("o");
    const controls = [
      screen.getByLabelText("Filter"),
      screen.getByRole("button", { name: "Status" }),
      screen.getByRole("link", { name: "Open full page of CheckRabi for 0" }),
      screen.getByRole("button", { name: "In preview" }),
    ];
    const region = screen.getByRole("complementary", { name: "Preview" });
    region.tabIndex = -1;
    for (const element of [...controls, region]) {
      element.focus();
      expect(element).toHaveFocus();
      expect(press(" ")).toBe(true);
    }
    expect(figure()).toBeNull();
    press("j");
    press("k");
    expect(press(" ")).toBe(false);
    expect(shown()).toBe("1 / 3");
  });

  it("has no accessibility violations", async () => {
    setup(items);
    press("j");
    press(" ");
    expect(figure()).toBeInTheDocument();
    vi.useRealTimers();
    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});

it("has no accessibility violations and tells the active row from the selected one", async () => {
  setup();
  press("j");
  const row = document.querySelector("[data-active]");
  expect(row).toHaveClass("ring-1", "ring-inset", "bg-base-200/60");
  expect(row).not.toHaveAttribute("aria-current");
  press("o");
  expect(row).toHaveClass("ring-1", "bg-primary/10");
  expect(row).toHaveAttribute("aria-current", "true");
  vi.useRealTimers();
  await act(async () => {
    await expectNoA11yViolations();
  });
});

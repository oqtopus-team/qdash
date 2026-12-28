import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";
import { SearchInput } from "@/components/ui/SearchInput";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});
/** Presses a key on the focused element, so it bubbles to the document as a real press does. */
function press(init: KeyboardEventInit) {
  return fireEvent.keyDown(document.activeElement ?? document.body, { bubbles: true, ...init });
}

function makeVisible(input: HTMLElement) {
  vi.spyOn(input, "getClientRects").mockReturnValue(
    Object.assign([new DOMRect()], { item: () => new DOMRect() }),
  );
}

describe("SearchInput", () => {
  it("focuses and selects the query with / without typing a slash", () => {
    const onChange = vi.fn();
    render(<SearchInput value="rabi" onChange={onChange} />);
    const input = screen.getByRole("textbox", { name: "Search" }) as HTMLInputElement;
    makeVisible(input);
    expect(press({ key: "/" })).toBe(false);
    expect(input).toHaveFocus();
    expect(input.selectionStart).toBe(0);
    expect(input.selectionEnd).toBe(4);
    expect(onChange).not.toHaveBeenCalled();
  });

  it("clears with Escape, keeps focus and lets empty-search Escape propagate", () => {
    const onChange = vi.fn();
    const onKeyDown = vi.fn();
    const { rerender } = render(
      <div onKeyDown={onKeyDown}>
        <SearchInput value="rabi" onChange={onChange} />
      </div>,
    );
    const input = screen.getByRole("textbox");
    fireEvent.keyDown(input, { key: "Escape", isComposing: true });
    expect(onChange).not.toHaveBeenCalled();
    onKeyDown.mockClear();
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onChange).toHaveBeenCalledWith("");
    expect(input).toHaveFocus();
    expect(onKeyDown).not.toHaveBeenCalled();
    rerender(
      <div onKeyDown={onKeyDown}>
        <SearchInput value="" onChange={onChange} />
      </div>,
    );
    fireEvent.keyDown(input, { key: "Escape" });
    expect(onKeyDown).toHaveBeenCalledOnce();
  });

  it("uses the custom clear handler and returns focus after clicking clear", () => {
    const onClear = vi.fn();
    const onChange = vi.fn();
    render(<SearchInput value="rabi" onChange={onChange} onClear={onClear} />);
    const button = screen.getByRole("button", { name: "Clear search" });
    button.focus();
    fireEvent.click(button);
    expect(onClear).toHaveBeenCalledOnce();
    expect(onChange).not.toHaveBeenCalled();
    expect(screen.getByRole("textbox")).toHaveFocus();
  });

  it("swaps the shortcut hint and the clear button as the query comes and goes", async () => {
    const { rerender } = render(<SearchInput value="" onChange={vi.fn()} />);
    expect(screen.getByText("/")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
    await expectNoA11yViolations();

    rerender(<SearchInput value="rabi" onChange={vi.fn()} />);
    const clear = screen.getByRole("button", { name: "Clear search" });
    expect(clear).not.toHaveAttribute("inert");
    await waitFor(() => expect(screen.queryByText("/")).toBeNull());
    await expectNoA11yViolations();

    rerender(<SearchInput value="" onChange={vi.fn()} />);
    expect(screen.getByText("/")).toBeInTheDocument();
    // The button is inert while it fades out, then leaves.
    expect(clear).toHaveAttribute("inert");
    await waitFor(() => expect(clear).not.toBeInTheDocument());
  });

  it.each(["input", "textarea", "select", "contenteditable"])(
    "does not interrupt typing in %s",
    (tag) => {
      render(<SearchInput value="" onChange={vi.fn()} />);
      makeVisible(screen.getByRole("textbox"));
      const editor = document.createElement(tag === "contenteditable" ? "div" : tag);
      if (tag === "contenteditable") editor.setAttribute("contenteditable", "true");
      editor.tabIndex = 0;
      document.body.appendChild(editor);
      editor.focus();
      fireEvent.keyDown(editor, { key: "/" });
      expect(editor).toHaveFocus();
      editor.remove();
    },
  );

  it.each(["combobox", "menu"])("does not steal focus from a %s", (role) => {
    render(
      <>
        <SearchInput value="" onChange={vi.fn()} />
        <div role={role} tabIndex={0}>
          Editor
        </div>
      </>,
    );
    makeVisible(screen.getByRole("textbox"));
    const editor = screen.getByRole(role);
    editor.focus();
    fireEvent.keyDown(editor, { key: "/" });
    expect(editor).toHaveFocus();
  });

  it("ignores shortcuts while a dialog is open", () => {
    render(
      <>
        <SearchInput value="" onChange={vi.fn()} />
        <div role="dialog" />
      </>,
    );
    const input = screen.getByRole("textbox");
    makeVisible(input);
    press({ key: "/" });
    expect(input).not.toHaveFocus();
  });

  it("ignores Ctrl and Meta, composition and repeated key presses", () => {
    render(<SearchInput value="" onChange={vi.fn()} />);
    const input = screen.getByRole("textbox");
    makeVisible(input);
    // Alt is left out: happy-dom reports AltGraph for any Alt press, and TanStack Hotkeys lets an
    // AltGr-typed character match its plain binding, as layouts that type `/` with AltGr need.
    for (const modifier of ["ctrlKey", "metaKey", "isComposing"]) {
      press({ key: "/", [modifier]: true });
      expect(input).not.toHaveFocus();
    }

    // Holding / focuses once; the auto-repeat that follows does not take focus back.
    press({ key: "/" });
    expect(input).toHaveFocus();
    input.blur();
    press({ key: "/", repeat: true });
    expect(input).not.toHaveFocus();
  });

  it("skips hidden fields and focuses only the first visible search", () => {
    render(
      <>
        <SearchInput value="" onChange={vi.fn()} placeholder="Hidden" />
        <SearchInput value="" onChange={vi.fn()} placeholder="First" />
        <SearchInput value="" onChange={vi.fn()} placeholder="Second" />
      </>,
    );
    makeVisible(screen.getByRole("textbox", { name: "First" }));
    makeVisible(screen.getByRole("textbox", { name: "Second" }));
    press({ key: "/" });
    expect(screen.getByRole("textbox", { name: "First" })).toHaveFocus();
  });
});

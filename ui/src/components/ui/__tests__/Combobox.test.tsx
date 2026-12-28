import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { Combobox, MultiCombobox } from "@/components/ui/Combobox";
import type { SelectOptionGroup } from "@/components/ui/selectOptions";
import { expectNoA11yViolations } from "@/test/a11y";

const FRUITS = [
  { value: "apple", label: "Apple" },
  { value: "banana", label: "Banana" },
  { value: "cherry", label: "Cherry" },
];

const GROUPS: SelectOptionGroup[] = [
  { label: "1Q Metrics", options: [{ value: "t1", label: "T1" }] },
  { label: "2Q Metrics", options: [{ value: "zx90", label: "ZX90 fidelity" }] },
];

afterEach(cleanup);

function openPopup() {
  fireEvent.click(screen.getByRole("button", { name: "Show options" }));
}

function typeQuery(query: string) {
  // Base UI opens the popup only for input events that carry an `inputType`.
  fireEvent.input(screen.getByRole("combobox"), {
    target: { value: query },
    inputType: "insertText",
  });
}

function ControlledCombobox({ initial = null }: { initial?: string | null }) {
  const [value, setValue] = useState<string | null>(initial);
  return (
    <>
      <label htmlFor="fruit">Fruit</label>
      <Combobox
        id="fruit"
        options={FRUITS}
        value={value}
        onValueChange={setValue}
        placeholder="Select fruit"
        clearable
      />
      <output data-testid="value">{value ?? "none"}</output>
    </>
  );
}

function ControlledMulti() {
  const [value, setValue] = useState<string[]>(["t1"]);
  return (
    <>
      <MultiCombobox
        aria-label="Parameters"
        options={GROUPS}
        value={value}
        onValueChange={setValue}
        placeholder="Select parameters"
      />
      <output data-testid="value">{value.join(",") || "none"}</output>
    </>
  );
}

describe("open button", () => {
  it.each([
    ["Combobox", <ControlledCombobox key="single" />],
    ["MultiCombobox", <ControlledMulti key="multi" />],
  ])("is marked while the %s popup is open so its chevron turns", (_name, element) => {
    render(element);
    const button = screen.getByRole("button", { name: "Show options" });
    expect(button).toHaveClass("group/select-trigger");
    expect(button.querySelector("svg")).toHaveClass(
      "group-data-[popup-open]/select-trigger:rotate-180",
      "motion-reduce:transition-none",
    );
    expect(button).not.toHaveAttribute("data-popup-open");

    openPopup();
    expect(button).toHaveAttribute("data-popup-open");
    fireEvent.keyDown(document.activeElement ?? document.body, { key: "Escape" });
    expect(button).not.toHaveAttribute("data-popup-open");
  });
});

describe("Combobox", () => {
  it("selects an option and shows its label in the input", () => {
    render(<ControlledCombobox />);
    openPopup();
    fireEvent.click(screen.getByRole("option", { name: "Banana" }));

    expect(screen.getByTestId("value").textContent).toBe("banana");
    expect(screen.getByLabelText<HTMLInputElement>("Fruit").value).toBe("Banana");
  });

  it("sizes the field as a DaisyUI input so it lines up with inputs and buttons", () => {
    render(<ControlledCombobox />);

    expect(screen.getByRole("combobox").parentElement?.classList).toContain("input");
  });

  it("filters options by the typed query", () => {
    render(<ControlledCombobox />);
    typeQuery("ch");

    expect(screen.getByRole("option", { name: "Cherry" })).toBeTruthy();
    expect(screen.queryByRole("option", { name: "Apple" })).toBeNull();
  });

  it("shows the empty message when nothing matches", () => {
    render(<ControlledCombobox />);
    typeQuery("zzz");

    // Base UI appends an invisible word joiner to the live-region text.
    expect(screen.getByText(/No options/)).toBeTruthy();
    expect(screen.queryByRole("option")).toBeNull();
  });

  it("selects the highlighted option with the keyboard", () => {
    render(<ControlledCombobox />);
    const input = screen.getByRole("combobox");
    // The first ArrowDown opens the list on the first option; the second moves down one.
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(screen.getByTestId("value").textContent).toBe("banana");
  });

  it("clears the selection from the clear button", () => {
    render(<ControlledCombobox initial="apple" />);
    fireEvent.click(screen.getByRole("button", { name: "Clear selection" }));

    expect(screen.getByTestId("value").textContent).toBe("none");
    expect(screen.queryByRole("button", { name: "Clear selection" })).toBeNull();
  });

  it("shows the placeholder when the parent clears the value", () => {
    const { rerender } = render(
      <Combobox aria-label="Fruit" options={FRUITS} value="apple" onValueChange={vi.fn()} />,
    );
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("Apple");

    rerender(
      <Combobox
        aria-label="Fruit"
        options={FRUITS}
        value={null}
        onValueChange={vi.fn()}
        placeholder="Select fruit"
      />,
    );
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
    expect(screen.getByPlaceholderText("Select fruit")).toBeTruthy();
  });

  it("keeps the selection when the input text is deleted and clearable is off", () => {
    const onValueChange = vi.fn();
    render(
      <Combobox aria-label="Fruit" options={FRUITS} value="apple" onValueChange={onValueChange} />,
    );
    const input = screen.getByRole<HTMLInputElement>("combobox");
    fireEvent.input(input, { target: { value: "" }, inputType: "deleteContentBackward" });

    expect(onValueChange).not.toHaveBeenCalled();

    fireEvent.keyDown(input, { key: "Escape" });
    fireEvent.blur(input);
    expect(input.value).toBe("Apple");
  });

  it("resyncs the input when the parent switches between options with the same label", () => {
    const twins = [
      { value: "chip-a", label: "Chip" },
      { value: "chip-b", label: "Chip" },
    ];
    const props = { "aria-label": "Chip", options: twins, onValueChange: vi.fn() };
    const { rerender } = render(<Combobox {...props} value="chip-a" />);
    typeQuery("Chi");

    rerender(<Combobox {...props} value="chip-b" />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("Chip");
  });

  it("keeps a value missing from the options selected, then shows its label once it loads", () => {
    const props = {
      "aria-label": "Fruit",
      value: "durian",
      onValueChange: vi.fn(),
      clearable: true,
    };
    const { rerender } = render(<Combobox {...props} options={FRUITS} />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("durian");
    expect(screen.getByRole("button", { name: "Clear selection" })).toBeTruthy();
    expect(props.onValueChange).not.toHaveBeenCalled();

    rerender(<Combobox {...props} options={[...FRUITS, { value: "durian", label: "Durian" }]} />);
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("Durian");
  });

  it("shows the placeholder for an empty value", () => {
    render(
      <Combobox
        aria-label="Fruit"
        options={FRUITS}
        value=""
        onValueChange={vi.fn()}
        placeholder="Select fruit"
      />,
    );
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  });

  it("renders grouped options under their headings", () => {
    render(<Combobox aria-label="Metric" options={GROUPS} value={null} onValueChange={vi.fn()} />);
    openPopup();

    const group = screen.getByRole("group", { name: "2Q Metrics" });
    expect(within(group).getByRole("option", { name: "ZX90 fidelity" })).toBeTruthy();
  });

  it("shows a loading message instead of options", () => {
    render(
      <Combobox aria-label="Fruit" options={FRUITS} value={null} onValueChange={vi.fn()} loading />,
    );
    openPopup();

    expect(screen.getByText("Loading…")).toBeTruthy();
    expect(screen.queryByRole("option")).toBeNull();
  });

  it("does not open when disabled", () => {
    render(
      <Combobox
        aria-label="Fruit"
        options={FRUITS}
        value={null}
        onValueChange={vi.fn()}
        disabled
      />,
    );
    openPopup();

    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.getByRole<HTMLInputElement>("combobox").disabled).toBe(true);
  });

  it("has no blocking accessibility violations while open", async () => {
    render(<ControlledCombobox initial="apple" />);
    openPopup();

    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});

describe("MultiCombobox", () => {
  it("adds an option as a chip", () => {
    render(<ControlledMulti />);
    openPopup();
    fireEvent.click(screen.getByRole("option", { name: "ZX90 fidelity" }));

    expect(screen.getByTestId("value").textContent).toBe("t1,zx90");
    expect(screen.getByRole("button", { name: "Remove ZX90 fidelity" })).toBeTruthy();
  });

  it("removes a chip from its remove button", () => {
    render(<ControlledMulti />);
    // The open popup hides the chips from the accessibility tree.
    fireEvent.click(screen.getByRole("button", { name: "Remove T1", hidden: true }));

    expect(screen.getByTestId("value").textContent).toBe("none");
    expect(screen.getByPlaceholderText("Select parameters")).toBeTruthy();
  });

  it("removes the last chip with Backspace in the empty input", () => {
    render(<ControlledMulti />);
    fireEvent.keyDown(screen.getByRole("combobox"), { key: "Backspace" });

    expect(screen.getByTestId("value").textContent).toBe("none");
  });

  it.each([
    { name: "reset", next: [] as string[] },
    { name: "replaced", next: ["zx90"] },
  ])("drops the search text when the parent value is $name", ({ next }) => {
    const props = { "aria-label": "Parameters", options: GROUPS, onValueChange: vi.fn() };
    const { rerender } = render(<MultiCombobox {...props} value={["t1"]} />);
    typeQuery("ZX");
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("ZX");

    rerender(<MultiCombobox {...props} value={next} />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  });

  it("drops the search text when the parent returns to the initial selection", () => {
    const props = { "aria-label": "Parameters", options: GROUPS, onValueChange: vi.fn() };
    const { rerender } = render(<MultiCombobox {...props} value={["t1"]} />);
    rerender(<MultiCombobox {...props} value={["zx90"]} />);
    typeQuery("ZX");

    rerender(<MultiCombobox {...props} value={["t1"]} />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  });

  it("drops the search text when the parent returns to a value the user emitted earlier", () => {
    function Harness({ external }: { external: string[] | null }) {
      const [value, setValue] = useState<string[]>(["t1"]);
      const [seenExternal, setSeenExternal] = useState(external);
      if (external !== seenExternal) {
        setSeenExternal(external);
        if (external) setValue(external);
      }
      return (
        <MultiCombobox
          aria-label="Parameters"
          options={GROUPS}
          value={value}
          onValueChange={setValue}
        />
      );
    }
    const { rerender } = render(<Harness external={null} />);
    // The open popup hides the chips from the accessibility tree.
    fireEvent.click(screen.getByRole("button", { name: "Remove T1", hidden: true }));
    rerender(<Harness external={["zx90"]} />);
    typeQuery("T");

    rerender(<Harness external={[]} />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  });

  it("keeps the search text when the parent echoes back its own change", () => {
    render(<ControlledMulti />);
    typeQuery("Z");
    // The open popup hides the chips from the accessibility tree.
    fireEvent.click(screen.getByRole("button", { name: "Remove T1", hidden: true }));

    expect(screen.getByTestId("value").textContent).toBe("none");
    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("Z");
  });

  it("keeps values missing from the options when another chip is removed", () => {
    const onValueChange = vi.fn();
    render(
      <MultiCombobox
        aria-label="Parameters"
        options={GROUPS}
        value={["t1", "loading-metric"]}
        onValueChange={onValueChange}
      />,
    );
    expect(
      screen.getByRole("button", { name: "Remove loading-metric", hidden: true }),
    ).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Remove T1", hidden: true }));

    expect(onValueChange).toHaveBeenCalledWith(["loading-metric"]);
  });

  it("treats an empty string as no selection unless an option uses it", () => {
    const props = { "aria-label": "Parameters", onValueChange: vi.fn(), placeholder: "Pick" };
    const { rerender } = render(<MultiCombobox {...props} options={[]} value={[""]} />);

    expect(screen.queryAllByRole("button", { name: /^Remove/, hidden: true })).toHaveLength(0);
    expect(screen.getByPlaceholderText("Pick")).toBeTruthy();

    rerender(
      <MultiCombobox {...props} options={[{ value: "", label: "Unassigned" }]} value={[""]} />,
    );
    expect(screen.getByRole("button", { name: "Remove Unassigned", hidden: true })).toBeTruthy();
  });

  it("drops the search text when the parent later sets a value it once rejected", () => {
    const props = { "aria-label": "Parameters", options: GROUPS, onValueChange: vi.fn() };
    const { rerender } = render(<MultiCombobox {...props} value={["t1"]} />);
    // The parent ignores this change, so the value stays ["t1"].
    fireEvent.click(screen.getByRole("button", { name: "Remove T1", hidden: true }));
    expect(props.onValueChange).toHaveBeenCalledWith([]);
    typeQuery("ZX");

    rerender(<MultiCombobox {...props} value={[]} />);

    expect(screen.getByRole<HTMLInputElement>("combobox").value).toBe("");
  });

  it("has no blocking accessibility violations", async () => {
    render(<ControlledMulti />);

    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});

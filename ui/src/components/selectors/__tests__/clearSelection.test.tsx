import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { ChipSelector } from "@/components/selectors/ChipSelector";
import { DateSelector } from "@/components/selectors/DateSelector";
import { ParameterSelector } from "@/components/selectors/ParameterSelector";
import { TaskSelector } from "@/components/selectors/TaskSelector";
import { expectNoA11yViolations } from "@/test/a11y";

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: {
      data: { chips: [{ chip_id: "chip-1", installed_at: null, activity_status: "active" }] },
    },
    isLoading: false,
    isError: false,
  }),
  useGetChipDates: () => ({
    data: { data: { data: ["20260701"] } },
    isLoading: false,
    isError: false,
  }),
}));

afterEach(cleanup);

/**
 * Renders a selector inside a parent that owns the selection state, plus a
 * button that clears it — the same shape as the filter bars that expose a
 * "Clear filter" button next to the selector.
 */
function renderWithClearButton(
  renderSelector: (value: string, onSelect: (value: string) => void) => React.ReactElement,
) {
  function Harness() {
    const [value, setValue] = useState("");
    return (
      <div>
        {renderSelector(value, setValue)}
        <button type="button" onClick={() => setValue("")}>
          Clear
        </button>
      </div>
    );
  }

  render(<Harness />);
}

function selectorInput() {
  return screen.getByRole<HTMLInputElement>("combobox");
}

function pickOption(label: string) {
  fireEvent.keyDown(selectorInput(), { key: "ArrowDown" });
  fireEvent.click(screen.getByRole("option", { name: label }));
}

function clearSelection() {
  fireEvent.click(screen.getByRole("button", { name: "Clear" }));
}

describe.each([
  {
    name: "ChipSelector",
    placeholder: "Select a chip",
    optionLabel: "chip-1",
    render: (value: string, onSelect: (value: string) => void) => (
      <ChipSelector selectedChip={value} onChipSelect={onSelect} />
    ),
  },
  {
    name: "TaskSelector",
    placeholder: "Select a task",
    optionLabel: "task-a",
    render: (value: string, onSelect: (value: string) => void) => (
      <TaskSelector tasks={[{ name: "task-a" }]} selectedTask={value} onTaskSelect={onSelect} />
    ),
  },
  {
    name: "DateSelector",
    placeholder: "Select a date",
    optionLabel: "2026/07/01",
    render: (value: string, onSelect: (value: string) => void) => (
      <DateSelector chipId="chip-1" selectedDate={value} onDateSelect={onSelect} />
    ),
  },
  {
    name: "ParameterSelector",
    placeholder: "Select parameter",
    optionLabel: "param-a",
    render: (value: string, onSelect: (value: string) => void) => (
      <ParameterSelector
        parameters={["param-a"]}
        selectedParameter={value}
        onParameterSelect={onSelect}
      />
    ),
  },
])("$name", ({ placeholder, optionLabel, render: renderSelector }) => {
  it("shows the picked option", () => {
    renderWithClearButton(renderSelector);
    pickOption(optionLabel);

    expect(selectorInput().value).toBe(optionLabel);
  });

  it("falls back to the placeholder once the parent clears the selection", () => {
    renderWithClearButton(renderSelector);
    pickOption(optionLabel);
    clearSelection();

    // An empty string from the parent must map to "no selection", not keep the
    // stale label in the input.
    expect(selectorInput().value).toBe("");
    expect(selectorInput().placeholder).toBe(placeholder);
  });

  it("has no blocking accessibility violations with a selection and with the popup open", async () => {
    renderWithClearButton(renderSelector);
    pickOption(optionLabel);
    // A closing popup keeps its listbox, no longer tied to the input, until its exit animation ends.
    await waitFor(() => expect(screen.queryByRole("listbox", { hidden: true })).toBeNull());
    await act(async () => {
      await expectNoA11yViolations();
    });

    fireEvent.keyDown(selectorInput(), { key: "ArrowDown" });
    expect(screen.getByRole("option", { name: optionLabel })).toBeTruthy();
    await act(async () => {
      await expectNoA11yViolations();
    });
  });
});

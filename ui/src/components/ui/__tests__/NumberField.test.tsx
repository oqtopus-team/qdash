import { createRef, useState } from "react";

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { NumberField, type NumberFieldProps } from "@/components/ui/NumberField";
import { expectNoA11yViolations } from "@/test/a11y";

afterEach(cleanup);

function ControlledField({
  initial = 5,
  onChange,
  ...props
}: Partial<Omit<NumberFieldProps, "value" | "onValueChange">> & {
  initial?: number | null;
  onChange?: (value: number | null) => void;
}) {
  const [value, setValue] = useState<number | null>(initial);
  return (
    <NumberField
      aria-label="Shots"
      value={value}
      onValueChange={(next) => {
        setValue(next);
        onChange?.(next);
      }}
      {...props}
    />
  );
}

function field() {
  return screen.getByRole("textbox", { name: "Shots" }) as HTMLInputElement;
}

describe("NumberField", () => {
  it("steps with the arrow keys, Shift and Alt included", () => {
    render(<ControlledField step={2} smallStep={0.5} largeStep={20} />);

    fireEvent.keyDown(field(), { key: "ArrowUp" });
    expect(field().value).toBe("7");
    fireEvent.keyDown(field(), { key: "ArrowDown" });
    fireEvent.keyDown(field(), { key: "ArrowDown" });
    expect(field().value).toBe("3");
    fireEvent.keyDown(field(), { key: "ArrowUp", shiftKey: true });
    expect(field().value).toBe("23");
    fireEvent.keyDown(field(), { key: "ArrowDown", altKey: true });
    expect(field().value).toBe("22.5");
  });

  it("steps from the stepper buttons", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    fireEvent.click(screen.getByRole("button", { name: "Increase" }));
    expect(onChange).toHaveBeenLastCalledWith(6);
    fireEvent.click(screen.getByRole("button", { name: "Decrease" }));
    expect(onChange).toHaveBeenLastCalledWith(5);
  });

  it("clamps steps to the bounds and jumps to them with Home and End", () => {
    render(<ControlledField initial={9} min={0} max={10} />);

    fireEvent.keyDown(field(), { key: "ArrowUp" });
    fireEvent.keyDown(field(), { key: "ArrowUp" });
    expect(field().value).toBe("10");
    fireEvent.keyDown(field(), { key: "Home" });
    expect(field().value).toBe("0");
    fireEvent.keyDown(field(), { key: "ArrowDown" });
    expect(field().value).toBe("0");
    fireEvent.keyDown(field(), { key: "End" });
    expect(field().value).toBe("10");
  });

  it("reports typed numbers at once and a cleared field as null", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: "42" } });
    expect(onChange).toHaveBeenLastCalledWith(42);
    fireEvent.change(field(), { target: { value: "" } });
    expect(onChange).toHaveBeenLastCalledWith(null);
  });

  it("keeps out-of-range text for the caller to validate when allowed", () => {
    const onChange = vi.fn();
    render(<ControlledField min={1} max={10} allowOutOfRange onChange={onChange} />);

    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: "50" } });
    fireEvent.blur(field());
    expect(onChange).toHaveBeenLastCalledWith(50);
    expect(field().value).toBe("50");
  });

  it.each([
    ["1e-3", 0.001],
    ["1E3", 1000],
    ["-2.5e-6", -2.5e-6],
    ["4.2e+2", 420],
  ])("accepts typed scientific notation %s", (text, expected) => {
    const onChange = vi.fn();
    render(<ControlledField allowOutOfRange onChange={onChange} />);

    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: text } });
    expect(onChange).toHaveBeenLastCalledWith(expected);
    expect(field().value).toBe(text);
  });

  it("lets the exponent key through and waits for a complete exponent", () => {
    const onChange = vi.fn();
    render(<ControlledField initial={null} onChange={onChange} />);

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "2" } });
    expect(fireEvent.keyDown(field(), { key: "e" })).toBe(true);
    fireEvent.change(field(), { target: { value: "2e" } });
    expect(fireEvent.keyDown(field(), { key: "-" })).toBe(true);
    fireEvent.change(field(), { target: { value: "2e-" } });
    expect(onChange.mock.calls).toEqual([[2]]);
    expect(field().value).toBe("2e-");

    fireEvent.change(field(), { target: { value: "2e-3" } });
    expect(onChange).toHaveBeenLastCalledWith(0.002);
  });

  it("accepts pasted scientific notation at the selection", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    fireEvent.focus(field());
    field().setSelectionRange(0, field().value.length);
    fireEvent.paste(field(), { clipboardData: { getData: () => "-2.5E-6" } });
    expect(onChange).toHaveBeenLastCalledWith(-2.5e-6);
    expect(field().value).toBe("-2.5E-6");
  });

  it("inserts pasted digits into an exponent draft at the caret", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "1e2" } });
    field().setSelectionRange(3, 3);
    fireEvent.paste(field(), { clipboardData: { getData: () => "3" } });

    expect(onChange).toHaveBeenLastCalledWith(1e23);
    expect(field().value).toBe("1e23");
    fireEvent.change(field(), { target: { value: "1e2" } });
    field().setSelectionRange(1, 1);
    fireEvent.paste(field(), { clipboardData: { getData: () => ".5" } });
    expect(onChange).toHaveBeenLastCalledWith(150);
    expect(field().value).toBe("1.5e2");
  });

  it("replaces an exponent draft with a pasted plain number and keeps focus", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "1e2" } });
    field().setSelectionRange(0, 3);
    fireEvent.paste(field(), { clipboardData: { getData: () => "25" } });

    expect(onChange).toHaveBeenLastCalledWith(25);
    expect(field().value).toBe("25");
    expect(document.activeElement).toBe(field());
    // Base UI holds the pasted value again, so it steps and blurs from 25.
    fireEvent.keyDown(field(), { key: "ArrowUp" });
    expect(onChange).toHaveBeenLastCalledWith(26);
    act(() => field().blur());
    expect(onChange).toHaveBeenLastCalledWith(26);
    expect(field().value).toBe("26");
  });

  it("ignores pasted text that is not a number in an exponent draft", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "1e2" } });
    field().setSelectionRange(0, 3);
    fireEvent.paste(field(), { clipboardData: { getData: () => "abc" } });

    expect(onChange.mock.calls).toEqual([[100]]);
    expect(field().value).toBe("1e2");
  });

  it("keeps a scientific value on blur and Enter, showing it in the field's format", () => {
    const onChange = vi.fn();
    render(<ControlledField onChange={onChange} />);

    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: "1E3" } });
    fireEvent.blur(field());
    expect(onChange.mock.calls).toEqual([[1000]]);
    expect(field().value).toBe("1,000");

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "1e-3" } });
    fireEvent.keyDown(field(), { key: "Enter" });
    expect(onChange).toHaveBeenLastCalledWith(0.001);
    expect(field().value).toBe("0.001");
    expect(document.activeElement).toBe(field());
    fireEvent.keyDown(field(), { key: "ArrowUp" });
    expect(field().value).toBe("1.001");
  });

  it("clamps a scientific value to the bounds unless out-of-range text is allowed", () => {
    const onChange = vi.fn();
    render(<ControlledField min={0} max={10} onChange={onChange} />);

    fireEvent.focus(field());
    fireEvent.change(field(), { target: { value: "1e3" } });
    expect(onChange).toHaveBeenLastCalledWith(10);
    fireEvent.blur(field());
    expect(field().value).toBe("10");
  });

  it("steps from a scientific value with the keys and the stepper buttons", () => {
    const onChange = vi.fn();
    render(<ControlledField min={-100} max={100} onChange={onChange} />);

    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "5e1" } });
    fireEvent.keyDown(field(), { key: "ArrowUp" });
    expect(onChange).toHaveBeenLastCalledWith(51);
    expect(field().value).toBe("51");
    expect(document.activeElement).toBe(field());

    fireEvent.change(field(), { target: { value: "2e1" } });
    fireEvent.click(screen.getByRole("button", { name: "Decrease" }));
    expect(onChange).toHaveBeenLastCalledWith(19);
    expect(field().value).toBe("19");

    fireEvent.change(field(), { target: { value: "1e9" } });
    fireEvent.keyDown(field(), { key: "Home" });
    expect(onChange).toHaveBeenLastCalledWith(-100);
  });

  it("reports nothing when focused and blurred without an edit, even if the format rounds", () => {
    const onChange = vi.fn();
    render(
      <ControlledField
        initial={1.2345678901234567}
        format={{ maximumSignificantDigits: 15, useGrouping: false }}
        onChange={onChange}
      />,
    );

    fireEvent.focus(field());
    fireEvent.blur(field());
    act(() => field().focus());
    act(() => field().blur());
    expect(onChange).not.toHaveBeenCalled();
  });

  it("marks an invalid value and disables every control", () => {
    render(
      <>
        <ControlledField aria-invalid aria-describedby="shots-error" disabled />
        <p id="shots-error">Too many shots</p>
      </>,
    );

    expect(field()).toHaveAttribute("aria-invalid", "true");
    expect(field()).toHaveAccessibleDescription("Too many shots");
    expect(field()).toBeDisabled();
    expect(screen.getByRole("button", { name: "Increase" })).toBeDisabled();
    expect(field().closest(".input")).toHaveClass("input-error");
  });

  it("shows a placeholder while the field is empty", () => {
    render(<ControlledField initial={null} placeholder="full sweep" />);

    expect(field()).toHaveAttribute("placeholder", "full sweep");
    expect(field().value).toBe("");
  });

  it("hands the input to an object ref and a callback ref, also after a remount", () => {
    const objectRef = createRef<HTMLInputElement>();
    const callbackRef = vi.fn();
    render(
      <>
        <ControlledField inputRef={objectRef} />
        <NumberField aria-label="Other" value={1} onValueChange={() => {}} inputRef={callbackRef} />
      </>,
    );

    expect(objectRef.current).toBe(field());
    expect(callbackRef).toHaveBeenLastCalledWith(screen.getByRole("textbox", { name: "Other" }));

    // Leaving an exponent draft remounts the Base UI field, so the ref must follow the new input.
    act(() => field().focus());
    fireEvent.change(field(), { target: { value: "1e2" } });
    act(() => field().blur());
    expect(objectRef.current).toBe(field());
    expect(objectRef.current?.isConnected).toBe(true);
  });

  it("renders a scrub label for the field", () => {
    render(<NumberField id="detuning" scrubLabel="Detuning" value={0} onValueChange={() => {}} />);
    expect(screen.getByRole("textbox", { name: "Detuning" })).toHaveAttribute("id", "detuning");
  });

  it("has no accessibility violations", async () => {
    render(
      <>
        <label htmlFor="shots-field">Shot count</label>
        <ControlledField id="shots-field" aria-label={undefined} size="sm" />
      </>,
    );
    expect(screen.getByRole("textbox", { name: "Shot count" })).toBeTruthy();
    await expectNoA11yViolations();
  });
});

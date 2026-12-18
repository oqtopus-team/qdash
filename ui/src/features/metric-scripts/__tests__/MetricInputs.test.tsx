import { useState } from "react";

import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { MetricInfo } from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

import { ParameterFields } from "../MetricInputs";
import { type ParamInputs, paramsFromInputs } from "../parameters";

afterEach(cleanup);

const METRIC: MetricInfo = {
  id: "detuning_window",
  title: "Detuning window",
  unit: "GHz",
  target: "qubit",
  hops: [1],
  has_legend: false,
  parameters: {
    window: { kind: "number", default: 1.2345678901234567, min: 0, unit: "GHz" },
    shots: { kind: "integer", default: 100, min: 1, max: 1000 },
  },
};

function Harness({ onChange }: { onChange: (inputs: ParamInputs) => void }) {
  const [inputs, setInputs] = useState<ParamInputs>({});
  return (
    <ParameterFields
      id="metric"
      metric={METRIC}
      inputs={inputs}
      onChange={(next) => {
        setInputs(next);
        onChange(next);
      }}
    />
  );
}

describe("ParameterFields", () => {
  it("shows an untouched default exactly and stores nothing on focus and blur", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const windowField = screen.getByLabelText("window (GHz)") as HTMLInputElement;

    expect(windowField.value).toBe("1.23456789012346");
    act(() => windowField.focus());
    act(() => windowField.blur());
    fireEvent.focus(windowField);
    fireEvent.blur(windowField);

    expect(onChange).not.toHaveBeenCalled();
  });

  it("stores a parameter typed in scientific notation", () => {
    const onChange = vi.fn();
    render(<Harness onChange={onChange} />);
    const windowField = screen.getByLabelText("window (GHz)");

    act(() => windowField.focus());
    fireEvent.change(windowField, { target: { value: "2.5e-3" } });
    act(() => windowField.blur());

    const inputs = onChange.mock.lastCall?.[0] as ParamInputs;
    expect(inputs).toEqual({ window: "0.0025" });
    expect(paramsFromInputs(METRIC, inputs)).toEqual({ params: { window: 0.0025 }, errors: {} });
  });

  it("reports an out-of-range scientific value instead of clamping it", () => {
    render(<Harness onChange={() => {}} />);

    fireEvent.change(screen.getByLabelText("shots"), { target: { value: "1e4" } });

    expect(screen.getByText("Must be at most 1000")).toBeInTheDocument();
    expect(screen.getByLabelText("shots")).toHaveAttribute("aria-invalid", "true");
  });

  it("has no accessibility violations", async () => {
    render(<Harness onChange={() => {}} />);
    await expectNoA11yViolations();
  });
});

import { cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vite-plus/test";

import { ParametersTable } from "../ParametersTable";

describe("ParametersTable", () => {
  afterEach(() => cleanup());

  it("shows the previous database value beside a persisted execution result", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{
          readout_frequency: {
            value: 6.123,
            unit: "GHz",
            previous_database_value: 5.987,
            database_updated: true,
          },
        }}
      />,
    );

    expect(screen.getByText("Previous")).toBeTruthy();
    expect(screen.getByText("New")).toBeTruthy();
    expect(screen.getByText("5.987000")).toBeTruthy();
    expect(screen.getByText("6.123000")).toBeTruthy();
    expect(screen.getByText("Calibration DB updated")).toBeTruthy();
  });

  it("labels a result that was recorded without updating the database", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{
          readout_frequency: {
            value: 6.123,
            unit: "GHz",
            database_updated: false,
            database_updates: [
              {
                parameter_name: "readout_frequency",
                updated_value: 6.123,
                updated: false,
              },
            ],
          },
        }}
      />,
    );

    expect(screen.getByText("Value")).toBeTruthy();
    expect(screen.queryByText("Previous")).toBeNull();
    expect(screen.getByText("Measurement only")).toBeTruthy();
    const destinations = screen.getByLabelText("Database destinations for readout_frequency");
    expect(within(destinations).getByText("Not applied to calibration database:")).toBeTruthy();
    expect(within(destinations).getByText("readout_frequency")).toBeTruthy();
  });

  it("shows every database publish target for one output", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{
          qubit_frequency: {
            value: 5.2,
            unit: "GHz",
            previous_database_value: 5.1,
            database_updated: true,
            database_updates: [
              {
                parameter_name: "qubit_frequency",
                previous_value: 5.1,
                updated_value: 5.2,
                updated: true,
              },
              {
                parameter_name: "control_frequency",
                previous_value: 5.0,
                updated_value: 5.2,
                updated: true,
              },
            ],
          },
        }}
      />,
    );

    const destinations = screen.getByLabelText("Database destinations for qubit_frequency");
    expect(within(destinations).getByText("Applied to calibration database:")).toBeTruthy();
    expect(within(destinations).getByText("qubit_frequency")).toBeTruthy();
    expect(within(destinations).getByText("control_frequency")).toBeTruthy();
    expect(within(destinations).queryByText("5.000000 → 5.200000")).toBeNull();
  });

  it("shows a recorded sweep as the constructor call that produced it", () => {
    render(
      <ParametersTable
        title="Run Parameters"
        parameters={{
          time_range: {
            value: [100, 500000, 51],
            value_type: "np.linspace",
            unit: "ns",
          },
          points: { value: [0, 4, 16], value_type: "list", unit: "ns" },
        }}
      />,
    );

    expect(screen.getByText("np.linspace(100, 500000, 51)")).toBeTruthy();
    expect(screen.getByText("[0,4,16]")).toBeTruthy();
  });

  it("labels a legacy result without update metadata as unknown", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{ readout_frequency: { value: 6.123, unit: "GHz" } }}
      />,
    );

    expect(screen.getByText("Update status unknown")).toBeTruthy();
  });

  it("collapses parameter groups declared by persisted UI metadata", () => {
    render(
      <ParametersTable
        title="Input Parameters"
        parameters={{
          qubit_frequency: { value: 5.1, unit: "GHz" },
          normalization_reference: { value: 0.25, unit: "a.u." },
        }}
        parameterDefinitions={{
          normalization_reference: {
            ui_group: "Normalization context",
            ui_group_collapsed: true,
          },
        }}
      />,
    );

    expect(screen.getByText("qubit_frequency")).toBeTruthy();
    const group = screen.getByText("Normalization context").closest("details");
    expect(group).not.toBeNull();
    expect(group).not.toHaveAttribute("open");
    expect(within(group as HTMLElement).getByText("normalization_reference")).toBeTruthy();
  });

  it.each([
    [-4e-7, "-4.0000e-7"],
    [-0.00002153, "-2.1530e-5"],
    [1e-4, "1.0000e-4"],
    [0, "0.000000"],
    [0.001, "0.001000"],
    [0.00523, "0.005230"],
    [6.123, "6.123000"],
  ])("formats stored value %s as %s with its stored unit", (value, shown) => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{ static_zz_interaction: { value, unit: "GHz" } }}
      />,
    );

    const row = screen.getByText("static_zz_interaction").closest("tr") as HTMLElement;
    expect(within(row).getByText(shown)).toBeTruthy();
    expect(within(row).getByText("GHz")).toBeTruthy();
  });

  it("keeps small previous and overridden values at the same precision", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{
          static_zz_interaction: {
            value: -0.00002153,
            unit: "GHz",
            previous_database_value: -4e-7,
            database_updated: true,
          },
        }}
        overrides={{ static_zz_interaction: { currentValue: 1e-4 } }}
      />,
    );

    expect(screen.getByText("-4.0000e-7")).toBeTruthy();
    expect(screen.getByText("-2.1530e-5")).toBeTruthy();
    expect(screen.getByText("1.0000e-4")).toBeTruthy();
  });

  it("renders non-finite values without throwing", () => {
    render(
      <ParametersTable
        title="Output Parameters"
        parameters={{
          not_a_number: { value: Number.NaN, unit: "GHz" },
          unbounded: { value: Number.POSITIVE_INFINITY, unit: "GHz" },
        }}
      />,
    );

    expect(screen.getByText("NaN")).toBeTruthy();
    expect(screen.getByText("Infinity")).toBeTruthy();
  });
});

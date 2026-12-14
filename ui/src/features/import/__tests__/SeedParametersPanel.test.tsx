import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { expectNoA11yViolations } from "@/test/a11y";

import { SeedParametersPanel } from "../SeedParametersPanel";

const mutate = vi.fn();
const deleteMutate = vi.fn();
const refetchComparison = vi.fn().mockResolvedValue(undefined);
const refetchQubits = vi.fn().mockResolvedValue(undefined);
const comparisonOverrides = vi.hoisted(() => ({
  extraQubits: {} as Record<
    string,
    { yaml_qid: string; yaml_value: number | string; qdash_value: null; status: "new" }
  >,
  extraParameters: {} as Record<string, unknown>,
  // Extra stored parameters per qid, merged into the chip's qubit list.
  extraQubitData: {} as Record<string, Record<string, { value: number; unit?: string }>>,
}));

vi.mock("@/components/selectors/ChipSelector", () => ({
  ChipSelector: ({
    selectedChip,
    onChipSelect,
  }: {
    selectedChip: string;
    onChipSelect: (chipId: string) => void;
  }) => (
    <button type="button" data-selected-chip={selectedChip} onClick={() => onChipSelect("chip-1")}>
      Choose chip
    </button>
  ),
}));

vi.mock("@/client/calibration/calibration", () => ({
  useCompareSeedValues: () => ({
    data: {
      data: {
        chip_id: "chip-1",
        parameters: {
          readout_frequency: {
            unit: "GHz",
            qubits: {
              "0": {
                yaml_qid: "Q00",
                yaml_value: 5.1,
                qdash_value: 5,
                status: "different",
              },
              "1": {
                yaml_qid: "Q01",
                yaml_value: 5.2,
                qdash_value: 5.2,
                status: "same",
              },
              "2": {
                yaml_qid: "Q02",
                yaml_value: 5.1234561,
                qdash_value: 5.1234564,
                status: "different",
              },
              "3": {
                yaml_qid: "Q03",
                yaml_value: 10.0005,
                qdash_value: null,
                status: "new",
              },
              "4": {
                yaml_qid: "Q04",
                yaml_value: 5.4,
                qdash_value: null,
                status: "new",
              },
              ...comparisonOverrides.extraQubits,
            },
          },
          ...comparisonOverrides.extraParameters,
        },
      },
    },
    isLoading: false,
    isError: false,
    isRefetching: false,
    refetch: refetchComparison,
  }),
  useImportSeedParameters: () => ({
    mutate,
    isPending: false,
    isSuccess: false,
    isError: false,
  }),
  useDeleteCalibrationParameter: () => ({
    mutate: deleteMutate,
    reset: vi.fn(),
    isPending: false,
    isSuccess: false,
    isError: false,
  }),
}));

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: {
      data: {
        chips: [
          {
            chip_id: "inactive-newer",
            installed_at: "2026-08-20T00:00:00Z",
            activity_status: "inactive",
          },
          {
            chip_id: "chip-1",
            installed_at: "2026-08-10T00:00:00Z",
            activity_status: "active",
          },
          {
            chip_id: "active-older",
            installed_at: "2026-08-01T00:00:00Z",
            activity_status: "active",
          },
        ],
      },
    },
  }),
  useListChipQubits: () => ({
    data: {
      data: {
        qubits: [
          {
            qid: "0",
            data: {
              readout_frequency: { value: 5, unit: "GHz" },
              coherence_time: { value: 42, unit: "us" },
              ...comparisonOverrides.extraQubitData["0"],
            },
          },
          {
            qid: "1",
            data: {
              readout_frequency: { value: 5.2, unit: "GHz" },
              ...comparisonOverrides.extraQubitData["1"],
            },
          },
          { qid: "2", data: { readout_frequency: { value: 5.1234564, unit: "GHz" } } },
          { qid: "3", data: { readout_frequency: { value: 10.0005, unit: "GHz" } } },
        ],
      },
    },
    isLoading: false,
    isError: false,
    refetch: refetchQubits,
  }),
}));

afterEach(() => {
  cleanup();
  mutate.mockReset();
  deleteMutate.mockReset();
  refetchComparison.mockClear();
  refetchQubits.mockClear();
  comparisonOverrides.extraQubits = {};
  comparisonOverrides.extraParameters = {};
  comparisonOverrides.extraQubitData = {};
});

function openImportView() {
  fireEvent.click(screen.getByRole("tab", { name: "Modify parameters" }));
}

describe("SeedParametersPanel", () => {
  it("selects the latest active chip by default", async () => {
    render(<SeedParametersPanel />);

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Choose chip" }).getAttribute("data-selected-chip"),
      ).toBe("chip-1");
    });
  });

  it("shows current calibration values even when they have no YAML candidate", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));

    expect(screen.getByText("coherence_time")).toBeTruthy();
    fireEvent.click(screen.getByText("coherence_time"));
    expect(
      screen
        .getAllByRole("columnheader")
        .map((header) => header.textContent?.trim())
        .filter(Boolean),
    ).toEqual(["Qubit", "Current QDash"]);
    expect(screen.getByText("42.0000")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Edit coherence_time for qubit 0" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Import from YAML/ })).toBeNull();
  });

  it("confirms before deleting a current calibration value", async () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 0" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Delete current readout_frequency for qubit 0" }),
    );

    expect(screen.getByText("Delete calibration value?")).toBeTruthy();
    expect(screen.getByText(/Historical results are retained/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Delete value" }));

    expect(deleteMutate).toHaveBeenCalledWith(
      { chipId: "chip-1", qid: "0", parameterName: "readout_frequency" },
      expect.any(Object),
    );
    const mutationOptions = deleteMutate.mock.calls[0]?.[1] as { onSuccess: () => Promise<void> };
    await mutationOptions.onSuccess();
    expect(refetchComparison).toHaveBeenCalledOnce();
    expect(refetchQubits).toHaveBeenCalledOnce();
  });

  it("separates read-only database values from importable YAML parameters", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    expect(screen.getByText("coherence_time")).toBeTruthy();
    fireEvent.click(screen.getByText("readout_frequency"));
    expect(screen.queryByText("Q04")).toBeNull();

    openImportView();

    expect(screen.queryByText("coherence_time")).toBeNull();
    fireEvent.click(screen.getByText("readout_frequency"));
    expect(screen.getByText("Q04")).toBeTruthy();
    expect(screen.getByRole("button", { name: /Import from YAML/ })).toBeTruthy();
  });

  it("shows enough precision to explain a diff status", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));

    expect(screen.getByText("5.123456100")).toBeTruthy();
    expect(screen.getByText("5.123456400")).toBeTruthy();
  });

  it("orders import values from YAML through current QDash to proposed", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));

    const headers = screen
      .getAllByRole("columnheader")
      .map((header) => header.textContent?.trim())
      .filter(Boolean);
    expect(headers).toEqual([
      "Qubit",
      "Select",
      "YAML (GHz)",
      "Current QDash",
      "Proposed",
      "Status",
      "Edit",
    ]);
  });

  it("recomputes a stale new status when the current value is available", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));

    const row = screen.getByText("Q03").closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLTableRowElement).getByText("Same")).toBeTruthy();
    expect(within(row as HTMLTableRowElement).queryByText("New")).toBeNull();
  });

  it("edits an incoming value and selects it for import", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));
    expect(screen.getByText("Q00")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 0" }));

    const input = screen.getByRole("textbox", {
      name: "Proposed value for readout_frequency, qubit 0",
    });
    fireEvent.change(input, { target: { value: "5.15" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(screen.getByText("5.100000000")).toBeTruthy();
    expect(screen.getByText("5.15000")).toBeTruthy();
    expect(screen.getAllByText("Edited").length).toBeGreaterThan(0);
    expect(
      screen.getByRole("checkbox", { name: "Select readout_frequency for qubit 0" }),
    ).toHaveProperty("checked", true);
  });

  it("allows editing a same value and resets it to a non-importable row", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "all" } });
    fireEvent.click(screen.getByText("readout_frequency"));
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 1" }));
    fireEvent.change(
      screen.getByRole("textbox", { name: "Proposed value for readout_frequency, qubit 1" }),
      { target: { value: "5.25" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    const checkbox = screen.getByRole("checkbox", {
      name: "Select readout_frequency for qubit 1",
    });
    expect(checkbox).toHaveProperty("checked", true);
    expect(checkbox).toHaveProperty("disabled", false);

    fireEvent.click(
      screen.getByRole("button", {
        name: "Reset readout_frequency for qubit 1 to YAML value",
      }),
    );

    expect(checkbox).toHaveProperty("checked", false);
    expect(checkbox).toHaveProperty("disabled", true);
  });

  it("reviews the exact values before importing", async () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.pointerDown(screen.getByRole("button", { name: /Import from YAML/ }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Review all YAML changes (3)" }));

    expect(screen.getByText("Review calibration updates")).toBeTruthy();
    expect(screen.getByText("5.00000 GHz")).toBeTruthy();
    expect(screen.getByText(/5.10000 GHz/)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Apply 3 values" }));

    expect(mutate).toHaveBeenCalledWith(
      {
        data: {
          chip_id: "chip-1",
          source: "manual",
          manual_data: {
            readout_frequency: {
              "0": { value: 5.1, unit: "GHz" },
              "2": { value: 5.1234561, unit: "GHz" },
              "4": { value: 5.4, unit: "GHz" },
            },
          },
        },
      },
      expect.any(Object),
    );

    const mutationOptions = mutate.mock.calls[0]?.[1] as { onSuccess: () => Promise<void> };
    await mutationOptions.onSuccess();
    expect(refetchComparison).toHaveBeenCalledOnce();
    expect(refetchQubits).toHaveBeenCalledOnce();
  });

  it.each(["8,2655", "Infinity", "", "abc"])(
    "rejects a non-numeric proposed value %j",
    async (raw) => {
      render(<SeedParametersPanel />);

      fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
      openImportView();
      fireEvent.click(screen.getByText("readout_frequency"));
      fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 0" }));
      const input = screen.getByRole("textbox", {
        name: "Proposed value for readout_frequency, qubit 0",
      });
      fireEvent.change(input, { target: { value: raw } });

      expect(screen.getByText("Enter a valid number.")).toBeTruthy();
      expect(input.getAttribute("aria-invalid")).toBe("true");
      expect(screen.getByRole("button", { name: "Save" })).toHaveProperty("disabled", true);
      await expectNoA11yViolations();

      fireEvent.keyDown(input, { key: "Enter" });
      expect(screen.getByRole("textbox", { name: /Proposed value/ })).toBe(input);
      expect(screen.queryByText("Edited")).toBeNull();

      fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
      fireEvent.pointerDown(screen.getByRole("button", { name: /Import from YAML/ }));
      fireEvent.click(await screen.findByRole("menuitem", { name: "Review all YAML changes (3)" }));
      fireEvent.click(screen.getByRole("button", { name: "Apply 3 values" }));

      const payload = mutate.mock.calls[0]?.[0] as {
        data: { manual_data: Record<string, Record<string, { value: unknown }>> };
      };
      const values = Object.values(payload.data.manual_data.readout_frequency).map(
        (entry) => entry.value,
      );
      expect(values.every((value) => typeof value === "number")).toBe(true);
    },
  );

  it.each([
    ["8.2655", 8.2655],
    ["8.2655e0", 8.2655],
    [" 1e-3 ", 0.001],
  ])("submits a numeric proposed value %j as a number", async (raw, expected) => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 0" }));
    const input = screen.getByRole("textbox", {
      name: "Proposed value for readout_frequency, qubit 0",
    });
    fireEvent.change(input, { target: { value: raw } });

    expect(screen.queryByText("Enter a valid number.")).toBeNull();
    expect(input.getAttribute("aria-invalid")).toBeNull();
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.queryByRole("textbox", { name: /Proposed value/ })).toBeNull();

    fireEvent.pointerDown(screen.getByRole("button", { name: /Import from YAML/ }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Review all YAML changes (3)" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply 3 values" }));

    expect(mutate).toHaveBeenCalledWith(
      {
        data: {
          chip_id: "chip-1",
          source: "manual",
          manual_data: {
            readout_frequency: {
              "0": { value: expected, unit: "GHz" },
              "2": { value: 5.1234561, unit: "GHz" },
              "4": { value: 5.4, unit: "GHz" },
            },
          },
        },
      },
      expect.any(Object),
    );
  });

  it("submits numeric YAML strings as numbers and drops non-numeric ones", async () => {
    comparisonOverrides.extraQubits = {
      "5": { yaml_qid: "Q05", yaml_value: "5.0", qdash_value: null, status: "new" },
      "6": { yaml_qid: "Q06", yaml_value: "8,2655", qdash_value: null, status: "new" },
    };
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));
    // Saving the unchanged YAML string clears the edit, so the YAML value itself is imported.
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 5" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    fireEvent.pointerDown(screen.getByRole("button", { name: /Import from YAML/ }));
    fireEvent.click(await screen.findByRole("menuitem", { name: "Review all YAML changes (4)" }));
    fireEvent.click(screen.getByRole("button", { name: "Apply 4 values" }));

    expect(mutate).toHaveBeenCalledWith(
      {
        data: {
          chip_id: "chip-1",
          source: "manual",
          manual_data: {
            readout_frequency: {
              "0": { value: 5.1, unit: "GHz" },
              "2": { value: 5.1234561, unit: "GHz" },
              "4": { value: 5.4, unit: "GHz" },
              "5": { value: 5, unit: "GHz" },
            },
          },
        },
      },
      expect.any(Object),
    );
  });

  it("cancels an edit without changing or selecting the value", () => {
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.click(screen.getByText("readout_frequency"));
    fireEvent.click(screen.getByRole("button", { name: "Edit readout_frequency for qubit 0" }));
    fireEvent.change(
      screen.getByRole("textbox", { name: "Proposed value for readout_frequency, qubit 0" }),
      { target: { value: "9.99" } },
    );
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

    expect(screen.queryByText("9.99000")).toBeNull();
    expect(
      screen.getByRole("checkbox", { name: "Select readout_frequency for qubit 0" }),
    ).toHaveProperty("checked", false);
  });

  it("flags mixed stored units instead of labeling the parameter with one qubit's unit", () => {
    comparisonOverrides.extraQubitData = {
      "0": { qubit_anharmonicity: { value: -0.203, unit: "GHz" } },
      "1": { qubit_anharmonicity: { value: -190.26, unit: "MHz" } },
    };
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    const header = screen.getByText("qubit_anharmonicity").closest("button") as HTMLElement;
    expect(within(header).getByText("Mixed units: GHz, MHz")).toBeTruthy();
    expect(within(header).queryByText("(GHz)")).toBeNull();

    fireEvent.click(header);
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((row) => row.textContent)).toEqual(["0-0.203000GHz", "1-190.260MHz"]);
  });

  it("flags a stored value without a unit", () => {
    comparisonOverrides.extraQubitData = {
      "0": { qubit_anharmonicity: { value: -0.35953, unit: "" } },
      "1": { qubit_anharmonicity: { value: -190.26, unit: "MHz" } },
    };
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    const header = screen.getByText("qubit_anharmonicity").closest("button") as HTMLElement;
    expect(within(header).getByText("Mixed units: MHz, no unit")).toBeTruthy();

    fireEvent.click(header);
    const row = screen.getByText("-0.359530").closest("tr") as HTMLTableRowElement;
    expect(within(row).getByText("no unit")).toBeTruthy();
  });

  it("compares and acts on each qubit in its own stored unit", async () => {
    comparisonOverrides.extraParameters = {
      qubit_anharmonicity: {
        unit: "GHz",
        qubits: {
          "0": { yaml_qid: "Q00", yaml_value: -0.203, qdash_value: -203, status: "same" },
          "1": { yaml_qid: "Q01", yaml_value: -0.203, qdash_value: -0.203, status: "different" },
        },
      },
    };
    comparisonOverrides.extraQubitData = {
      "0": { qubit_anharmonicity: { value: -203, unit: "MHz" } },
      "1": { qubit_anharmonicity: { value: -0.203, unit: "" } },
    };
    render(<SeedParametersPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Choose chip" }));
    openImportView();
    fireEvent.change(screen.getByLabelText("Show"), { target: { value: "all" } });
    fireEvent.click(screen.getByText("qubit_anharmonicity"));

    // -203 MHz equals -0.203 GHz; the unitless -0.203 has an unknown scale.
    const sameRow = screen.getByText("-203.000").closest("tr") as HTMLTableRowElement;
    expect(within(sameRow).getByText("Same")).toBeTruthy();
    expect(within(sameRow).getByText("MHz")).toBeTruthy();
    const unitlessRow = screen
      .getByRole("checkbox", { name: "Select qubit_anharmonicity for qubit 1" })
      .closest("tr") as HTMLTableRowElement;
    expect(within(unitlessRow).getByText("Diff")).toBeTruthy();
    expect(within(unitlessRow).getByText("no unit")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Edit qubit_anharmonicity for qubit 0" }));
    fireEvent.click(
      screen.getByRole("button", { name: "Delete current qubit_anharmonicity for qubit 0" }),
    );
    expect(screen.getByText(/\(-203\.000 MHz\)/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
    await expectNoA11yViolations();
  });
});

import { describe, expect, it } from "vite-plus/test";

import { canCreatePresetChip, resolveChipSetupMode } from "@/features/chip/chipSetupMode";
import type { ConfigPresetResponse } from "@/schemas";

function preset(presetId: string, templateId: string): ConfigPresetResponse {
  return {
    preset_id: presetId,
    name: `${presetId} device`,
    description: "",
    topology_id: "square-lattice-mux-16",
    n_qubits: 16,
    mux_count: 4,
    workflow_template_id: templateId,
  };
}

describe("resolveChipSetupMode", () => {
  it("waits while the deployment is unknown and reports a failed check", () => {
    expect(resolveChipSetupMode(undefined, { isError: false })).toEqual({
      kind: "pending",
      failed: false,
    });
    expect(resolveChipSetupMode(undefined, { isError: true })).toEqual({
      kind: "pending",
      failed: true,
    });
  });

  it("sets up hardware when the deployment backend publishes no preset", () => {
    const mode = resolveChipSetupMode(
      { available: true, sources: [], deployment_backend: "qubex", presets: [] },
      { isError: false },
    );
    expect(mode).toEqual({ kind: "hardware" });
    expect(canCreatePresetChip(mode)).toBe(false);
  });

  it.each([
    ["qubex_emulator", "qubex_emulator", "qubex_emulator_calibration"],
    ["my_sim", "my_sim_preset", "my_sim_calibration"],
  ])("creates %s chips from the backend's preset", (backend, presetId, templateId) => {
    const offered = preset(presetId, templateId);
    const mode = resolveChipSetupMode(
      { available: true, sources: [], deployment_backend: backend, presets: [offered] },
      { isError: false },
    );
    expect(mode).toEqual({ kind: "preset", backend, preset: offered, configAvailable: true });
    expect(canCreatePresetChip(mode)).toBe(true);
  });

  it("blocks preset creation while no configuration tree is mounted", () => {
    const mode = resolveChipSetupMode(
      {
        available: false,
        sources: [],
        deployment_backend: "my_sim",
        presets: [preset("my_sim_preset", "my_sim_calibration")],
      },
      { isError: false },
    );
    expect(mode.kind).toBe("preset");
    expect(canCreatePresetChip(mode)).toBe(false);
  });
});

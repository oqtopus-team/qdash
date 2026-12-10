import type { ConfigPresetResponse, ListConfigSourcesResponse } from "@/schemas";

/** Preset (and deployment backend) of the Qubex emulator's virtual device. */
export const QUBEX_EMULATOR_PRESET_ID = "qubex_emulator";

/**
 * How the Create Chip dialog sets up a new chip on this deployment.
 *
 * - `pending`: the deployment is not known yet (loading, or the check failed); show no setup
 *   controls, so an emulator deployment never shows hardware controls.
 * - `hardware`: the deployment calibrates real devices; choose the topology and wiring.
 * - `qubex_emulator`: the deployment runs the Qubex emulator backend; every chip is its fixed
 *   virtual device and QDash generates the configuration. `preset` is null when the API does not
 *   offer it, and `configAvailable` is false when no configuration tree is mounted; both block
 *   creation.
 */
export type ChipSetupMode =
  | { kind: "pending"; failed: boolean }
  | { kind: "hardware" }
  | {
      kind: "qubex_emulator";
      preset: ConfigPresetResponse | null;
      configAvailable: boolean;
    };

export function resolveChipSetupMode(
  data: ListConfigSourcesResponse | undefined,
  { isError }: { isError: boolean },
): ChipSetupMode {
  if (isError) return { kind: "pending", failed: true };
  if (!data) return { kind: "pending", failed: false };
  const preset = data.presets?.find((item) => item.preset_id === QUBEX_EMULATOR_PRESET_ID) ?? null;
  if (data.deployment_backend === QUBEX_EMULATOR_PRESET_ID || preset) {
    return { kind: "qubex_emulator", preset, configAvailable: data.available };
  }
  return { kind: "hardware" };
}

/** Whether an emulator deployment can create its virtual chip now. */
export function canCreateEmulatorChip(mode: ChipSetupMode): mode is {
  kind: "qubex_emulator";
  preset: ConfigPresetResponse;
  configAvailable: true;
} {
  return mode.kind === "qubex_emulator" && mode.preset !== null && mode.configAvailable;
}

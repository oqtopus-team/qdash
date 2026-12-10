import type { ConfigPresetResponse, ListConfigSourcesResponse } from "@/schemas";

/**
 * How the Create Chip dialog sets up a new chip on this deployment.
 *
 * - `pending`: the deployment is not known yet (loading, or the check failed); show no setup
 *   controls, so a preset deployment never shows hardware controls.
 * - `hardware`: the deployment calibrates real devices; choose the topology and wiring.
 * - `preset`: the deployment backend publishes a configuration preset, such as the Qubex
 *   emulator's virtual device; every chip is that device and QDash generates the configuration.
 *   `configAvailable` is false when no configuration tree is mounted, which blocks creation.
 */
export type ChipSetupMode =
  | { kind: "pending"; failed: boolean }
  | { kind: "hardware" }
  | {
      kind: "preset";
      /** The deployment backend, which runs the preset's flow template. */
      backend: string;
      preset: ConfigPresetResponse;
      configAvailable: boolean;
    };

export function resolveChipSetupMode(
  data: ListConfigSourcesResponse | undefined,
  { isError }: { isError: boolean },
): ChipSetupMode {
  if (isError) return { kind: "pending", failed: true };
  if (!data) return { kind: "pending", failed: false };
  // The API lists only the presets of the deployment backend, in the manifest's order.
  const preset = data.presets?.[0];
  if (preset && data.deployment_backend) {
    return {
      kind: "preset",
      backend: data.deployment_backend,
      preset,
      configAvailable: data.available,
    };
  }
  return { kind: "hardware" };
}

/** Whether a preset deployment can create its chip now. */
export function canCreatePresetChip(mode: ChipSetupMode): boolean {
  return mode.kind === "preset" && mode.configAvailable;
}

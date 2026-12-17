type ScaledFamily = "frequency" | "time";

// Size of each unit in its family's SI base unit (Hz or s).
const SCALED_UNITS: Record<string, { family: ScaledFamily; factor: number }> = {
  Hz: { family: "frequency", factor: 1 },
  kHz: { family: "frequency", factor: 1e3 },
  KHz: { family: "frequency", factor: 1e3 },
  MHz: { family: "frequency", factor: 1e6 },
  GHz: { family: "frequency", factor: 1e9 },
  s: { family: "time", factor: 1 },
  ms: { family: "time", factor: 1e-3 },
  μs: { family: "time", factor: 1e-6 },
  µs: { family: "time", factor: 1e-6 },
  us: { family: "time", factor: 1e-6 },
  ns: { family: "time", factor: 1e-9 },
};

/** The family and SI factor of a frequency or time unit, or `undefined` for any other unit. */
export function scaledUnit(
  unit: string | null | undefined,
): { family: ScaledFamily; factor: number } | undefined {
  const key = unit?.trim() ?? "";
  return Object.prototype.hasOwnProperty.call(SCALED_UNITS, key) ? SCALED_UNITS[key] : undefined;
}

/**
 * Converts `value` from one frequency or time unit to another of the same family.
 *
 * Returns `null` when either unit is missing, unknown, or in another family: a value
 * without a unit has an unknown scale and is never assumed to be in the target unit.
 */
export function convertScaledValue(
  value: number,
  fromUnit: string | null | undefined,
  toUnit: string | null | undefined,
): number | null {
  const source = scaledUnit(fromUnit);
  const target = scaledUnit(toUnit);
  if (!source || !target || source.family !== target.family) return null;
  return (value * source.factor) / target.factor;
}

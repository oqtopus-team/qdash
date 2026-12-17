import { formatComparisonValue, summarizeUnits, type ParameterData } from "./seedParameters";

/**
 * The unit shown next to a parameter name. Values stored in more than one unit, or some
 * without a unit, are flagged instead of labeled with one qubit's unit.
 */
export function ParameterUnitLabel({ paramData }: { paramData: ParameterData }) {
  const { units, hasMissing } = summarizeUnits(paramData.qubits);
  if (units.length + (hasMissing ? 1 : 0) > 1) {
    const listed = hasMissing ? [...units, "no unit"] : units;
    return (
      <span className="badge badge-warning badge-soft badge-sm">
        Mixed units: {listed.join(", ")}
      </span>
    );
  }
  if (hasMissing) {
    return <span className="badge badge-ghost badge-sm">No unit</span>;
  }
  const unit = units[0] ?? paramData.unit;
  return unit ? <span className="text-xs text-base-content/50">({unit})</span> : null;
}

/** A current QDash value with the unit it is stored in, flagging a value without one. */
export function CurrentValue({
  value,
  unit,
  detailed,
}: {
  value: number | string | null;
  unit: string | undefined;
  detailed: boolean;
}) {
  const hasValue = value !== null && value !== undefined;
  return (
    <span className="inline-flex items-center gap-1">
      <span title={String(value ?? "-")}>{formatComparisonValue(value, detailed)}</span>
      {hasValue &&
        (unit?.trim() ? (
          <span className="font-sans text-base-content/50">{unit}</span>
        ) : (
          <span className="badge badge-warning badge-soft badge-xs font-sans">no unit</span>
        ))}
    </span>
  );
}

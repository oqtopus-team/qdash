import { formatParameterValue } from "@/lib/formatParameterValue";
import { formatSweepValue } from "@/lib/utils/task-parameters";

interface ParameterRow {
  name: string;
  value: string;
  description: string | null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function formatRawValue(value: unknown, valueType: unknown): string {
  const sweep = formatSweepValue(valueType, value);
  if (sweep !== null) return sweep;
  if (typeof value === "object" && value !== null) return JSON.stringify(value);
  return formatParameterValue(value);
}

/** `value ± error unit` for a parameter entry, or the bare value when it carries no metadata. */
function parameterRow(name: string, entry: unknown): ParameterRow {
  if (!isRecord(entry) || !("value" in entry)) {
    return { name, value: formatRawValue(entry, undefined), description: null };
  }
  const { value, value_type: valueType, error, unit, description } = entry;
  let text = formatRawValue(value, valueType);
  // A zero error means none was estimated, matching the task detail modal.
  if (typeof error === "number" && error !== 0) text += ` ± ${formatParameterValue(error)}`;
  if (typeof unit === "string" && unit.length > 0) text += ` ${unit}`;
  return {
    name,
    value: text,
    description: typeof description === "string" && description.length > 0 ? description : null,
  };
}

/** Compact name and value rows for a narrow side panel, one parameter per row. */
export function TaskParameterList({
  parameters,
  label,
}: {
  parameters: Record<string, unknown>;
  label: string;
}) {
  const rows = Object.entries(parameters).map(([name, entry]) => parameterRow(name, entry));
  return (
    <dl aria-label={label} className="flex flex-col divide-y divide-base-300 text-xs">
      {rows.map((row) => (
        <div key={row.name} className="flex min-w-0 items-baseline justify-between gap-3 py-1">
          <dt className="min-w-0 truncate text-base-content/70" title={row.description ?? row.name}>
            {row.name}
          </dt>
          <dd className="max-w-[60%] text-right font-mono tabular-nums break-all">{row.value}</dd>
        </div>
      ))}
    </dl>
  );
}

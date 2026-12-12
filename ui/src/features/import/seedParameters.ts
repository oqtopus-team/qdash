export const STATUS_STYLES = {
  new: "badge-success",
  different: "badge-warning",
  same: "badge-ghost",
} as const;

export const STATUS_LABELS = {
  new: "New",
  different: "Diff",
  same: "Same",
} as const;

export function formatValue(value: number | string | null | undefined): string {
  if (value === null || value === undefined) return "-";
  if (typeof value === "number") {
    if (value === 0) return "0";
    if (Math.abs(value) < 0.0001 || Math.abs(value) > 10000) {
      return value.toExponential(4);
    }
    return value.toPrecision(6);
  }
  return String(value);
}

export function formatComparisonValue(
  value: number | string | null | undefined,
  detailed: boolean,
): string {
  if (!detailed || typeof value !== "number") return formatValue(value);
  if (value === 0) return "0";
  if (Math.abs(value) < 0.0001 || Math.abs(value) > 10000) {
    return value.toExponential(9);
  }
  return value.toPrecision(10);
}

export function valuesEqual(candidate: number | string, current: number | string): boolean {
  if (typeof candidate !== "number" || typeof current !== "number") return candidate === current;
  if (candidate === 0 || current === 0) return Math.abs(candidate - current) < 1e-9;
  return Math.abs(candidate - current) / Math.max(Math.abs(candidate), Math.abs(current)) < 1e-9;
}

export interface QubitData {
  yaml_qid?: string;
  yaml_value: number | string | null;
  qdash_value: number | string | null;
  status: "new" | "same" | "different";
}

export interface ParameterData {
  unit: string;
  qubits: Record<string, QubitData>;
}

export interface CompareData {
  chip_id: string;
  parameters: Record<string, ParameterData>;
}

interface QubitCalibrationData {
  qid: string;
  data?: Record<string, unknown>;
}

export interface QubitListData {
  qubits: QubitCalibrationData[];
}

export function calibrationValue(raw: unknown): { value: number | string; unit: string } | null {
  if (typeof raw === "number" || typeof raw === "string") return { value: raw, unit: "" };
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw as { value?: unknown; unit?: unknown };
  if (typeof candidate.value !== "number" && typeof candidate.value !== "string") return null;
  return {
    value: candidate.value,
    unit: typeof candidate.unit === "string" ? candidate.unit : "",
  };
}

export interface ImportEntry {
  parameterName: string;
  qid: string;
  value: number | string;
  yamlValue: number | string | null;
  currentValue: number | string | null;
  unit: string;
  edited: boolean;
}

export interface DeleteTarget {
  parameterName: string;
  qid: string;
  value: number | string;
  unit: string;
}

export type SeedViewMode = "database" | "import";
export type SeedStatusFilter = "changes" | "all" | QubitData["status"];
export type ImportMode = "all" | "selected";

export function parseImportValue(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const numeric = Number(trimmed);
  return Number.isFinite(numeric) ? numeric : null;
}

/** Coerce a YAML-provided value to the number the import API accepts, or null. */
export function normalizeImportValue(value: number | string | null): number | null {
  if (typeof value === "string") return parseImportValue(value);
  return value !== null && Number.isFinite(value) ? value : null;
}

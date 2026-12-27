import { demoFileUrl } from "@/lib/demo/demoFiles";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";

/** URL that serves a calibration figure (image or Plotly JSON) by its stored path. */
export function executionFigureUrl(path: string): string {
  if (IS_DEMO_MODE) return demoFileUrl(path);
  return `/api/executions/figure?path=${encodeURIComponent(path)}`;
}

/** URL that serves any execution artifact file, such as raw data, by its stored path. */
export function executionArtifactUrl(path: string): string {
  if (IS_DEMO_MODE) return demoFileUrl(path);
  return `/api/executions/artifact?path=${encodeURIComponent(path)}`;
}

/** Lowercase extension of an artifact path without the dot, or "" when it has none. */
export function artifactExtension(path: string): string {
  const name = path.split("/").pop() ?? "";
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
}

/** Whether an artifact is a NetCDF file, the only raw data format the API can preview. */
export function isNetcdfArtifact(path: string): boolean {
  return artifactExtension(path) === "nc";
}

const BYTE_UNITS = ["B", "KB", "MB", "GB", "TB"] as const;

/** Human-readable size in binary (1024-based) units, such as "1.5 MB". */
export function formatByteSize(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "";
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < BYTE_UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  const digits = unit === 0 || value >= 10 ? 0 : 1;
  return `${value.toFixed(digits)} ${BYTE_UNITS[unit]}`;
}

/** First stored figure path of a task result, which may hold one path or a list. */
export function firstFigurePath(figurePath: string | string[] | null | undefined): string | null {
  if (Array.isArray(figurePath)) return figurePath[0] || null;
  return figurePath || null;
}

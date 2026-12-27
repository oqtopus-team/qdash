/** Directory of the snapshot `scripts/generate_demo_snapshot.py` writes, relative to the page. */
export const DEMO_DATA_BASE = `${import.meta.env.BASE_URL}demo-data/`;

/**
 * URL of a calibration file (figure, Plotly JSON, raw data) in the snapshot. The generator stores
 * each file under its own path, so `<img>` and download links need no manifest lookup.
 */
export function demoFileUrl(path: string): string {
  const segments = path.split("/").filter((segment) => segment !== "" && segment !== ".");
  return `${DEMO_DATA_BASE}files/${segments.map(encodeURIComponent).join("/")}`;
}

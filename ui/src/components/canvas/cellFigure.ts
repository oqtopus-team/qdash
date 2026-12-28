import { type ChipTaskRow, detailTaskId, rowVersion } from "@/lib/utils/chipTaskRow";
import { firstFigurePath } from "@/lib/utils/executionFiles";

/** The figure a chip cell shows: a stored file, or the thumbnail of a result read as a summary. */
export type CellFigure =
  | { kind: "file"; key: string; path: string }
  | { kind: "thumbnail"; key: string; taskId: string };

/** The first figure of a chip row, or null when it has none. Equal figures have equal keys. */
export function cellFigure(row: ChipTaskRow | null): CellFigure | null {
  if (!row) return null;
  const path = firstFigurePath(row.figure_path);
  if (path !== null) return { kind: "file", key: `file:${path}`, path };
  const taskId = detailTaskId(row);
  if (taskId === null || !row.figure_count) return null;
  return { kind: "thumbnail", key: `thumbnail:${rowVersion(row)}`, taskId };
}

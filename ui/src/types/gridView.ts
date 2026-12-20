/** `pan-zoom` renders the grid with pan and zoom; `region` locks it at its cell size. */
export type GridViewMode = "pan-zoom" | "region";

/** Row and column of a square region of the grid, in region units. */
export interface GridRegion {
  row: number;
  col: number;
}

/** `figures` draws each cell's result figure; `status` draws a status-colored tile instead. */
export type GridDisplayMode = "figures" | "status";

/**
 * State of the command palette: whether it is open, the search text, and the scopes that narrow
 * it. A scope is a mode entered with a prefix character (`>`, `/`, `#`, `@`, `?`) or a drill-down
 * subpage such as the theme list. The page scope (Tasks, Overview, Metrics) follows the current
 * route, so the state only records whether the user has kept it.
 */

type PaletteMode = "commands" | "resources" | "items" | "projects" | "help";

/** A mode, or a subpage opened from a command; the last entry decides what the list shows. */
export type PaletteView = PaletteMode | "theme";

export type PageScope = "tasks" | "overview" | "metrics";

interface ModeDefinition {
  mode: PaletteMode;
  prefix: string;
  label: string;
  description: string;
}

export const PALETTE_MODES: readonly ModeDefinition[] = [
  {
    mode: "commands",
    prefix: ">",
    label: "Commands",
    description: "Create, run actions, change theme, or switch project",
  },
  {
    mode: "resources",
    prefix: "/",
    label: "Files",
    description: "Jump to workflows, tasks, knowledge, and dashboards",
  },
  {
    mode: "items",
    prefix: "#",
    label: "Items",
    description: "Find forum threads, calibration sessions, and executions",
  },
  {
    mode: "projects",
    prefix: "@",
    label: "Projects",
    description: "Switch to another project",
  },
  {
    mode: "help",
    prefix: "?",
    label: "Modes",
    description: "List the search modes",
  },
];

export const VIEW_LABELS: Record<PaletteView, string> = {
  commands: "> Commands",
  resources: "/ Files",
  items: "# Items",
  projects: "@ Projects",
  help: "? Modes",
  theme: "Theme",
};

export const PAGE_SCOPE_LABELS: Record<PageScope, string> = {
  tasks: "Tasks",
  overview: "Overview",
  metrics: "Metrics",
};

const MODE_BY_PREFIX = new Map(PALETTE_MODES.map((definition) => [definition.prefix, definition]));

export function pageScopeForPath(pathname: string): PageScope | null {
  if (pathname === "/tasks") return "tasks";
  if (pathname === "/overview") return "overview";
  if (pathname === "/metrics") return "metrics";
  return null;
}

export interface PaletteState {
  open: boolean;
  search: string;
  stack: PaletteView[];
  /** The route's page scope applies until the user removes it. */
  pageScopeActive: boolean;
}

export type PaletteAction =
  | { type: "toggle" }
  | { type: "openCommands" }
  | { type: "close" }
  | { type: "search"; value: string }
  | { type: "enter"; view: PaletteView; replace?: boolean }
  | { type: "truncate"; length: number }
  | { type: "removePageScope" }
  | { type: "pop" }
  | { type: "clear" };

export const initialPaletteState: PaletteState = {
  open: false,
  search: "",
  stack: [],
  pageScopeActive: false,
};

/** Opening always starts fresh: no leftover search, mode, or subpage from the last visit. */
const OPENED: PaletteState = {
  open: true,
  search: "",
  stack: [],
  pageScopeActive: true,
};

export function paletteReducer(state: PaletteState, action: PaletteAction): PaletteState {
  switch (action.type) {
    case "toggle":
      return state.open ? { ...state, open: false } : OPENED;
    case "openCommands":
      return { ...OPENED, stack: ["commands"], pageScopeActive: false };
    case "close":
      return { ...state, open: false };
    case "search": {
      // A prefix typed into an empty, unscoped input becomes a mode chip, so the text left in
      // the input is plain search text that cmdk can filter on.
      const definition = MODE_BY_PREFIX.get(action.value.charAt(0));
      if (state.search === "" && state.stack.length === 0 && definition) {
        return {
          ...state,
          stack: [definition.mode],
          search: action.value.slice(1),
        };
      }
      return { ...state, search: action.value };
    }
    case "enter": {
      const base = action.replace ? state.stack.slice(0, -1) : state.stack;
      return { ...state, stack: [...base, action.view], search: "" };
    }
    case "truncate":
      return {
        ...state,
        stack: state.stack.slice(0, action.length),
        search: "",
      };
    case "removePageScope":
      return { ...state, pageScopeActive: false };
    case "pop":
      if (state.stack.length > 0) return { ...state, stack: state.stack.slice(0, -1) };
      return { ...state, pageScopeActive: false };
    case "clear":
      return { ...state, search: "", stack: [], pageScopeActive: false };
  }
}

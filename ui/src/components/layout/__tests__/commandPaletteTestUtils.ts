import { fireEvent, screen } from "@testing-library/react";
import { vi } from "vite-plus/test";

/**
 * Shared doubles for the command palette test files. Each file registers them with
 * `vi.mock(path, async () => (await import("./commandPaletteTestUtils")).mockModules[path])`,
 * so both files assert against the same spies.
 */

export const switchProject = vi.fn();
export const setTheme = vi.fn();
export const success = vi.fn();
export const error = vi.fn();
export const openGeneralChat = vi.fn();
export const taskInfoRequests = vi.fn();
export const flowRequests = vi.fn();
export const knowledgeRequests = vi.fn();
export const dashboardRequests = vi.fn();
export const forumRequests = vi.fn();
export const sessionRequests = vi.fn();
export const chipRequests = vi.fn();
export const executionRequests = vi.fn();
export const mockCanEdit = vi.fn(() => false);

const DEFAULT_PROJECTS = [
  { project_id: "project-1", name: "Current lab" },
  { project_id: "project-2", name: "Calibration lab" },
];
export const mockProjects = vi.fn(() => DEFAULT_PROJECTS);
export const mockProjectId = vi.fn((): string | null => "project-1");

interface ChipDouble {
  chip_id: string;
  qubit_count?: number;
  installed_at?: string;
  activity_status?: "active" | "inactive";
}

const DEFAULT_CHIPS: ChipDouble[] = [{ chip_id: "64Qv3" }];
/** The current project's chips, as the chip list returns them. */
export const mockChips = vi.fn((): ChipDouble[] => DEFAULT_CHIPS);

interface ForumPostDouble {
  id: string;
  number: number | null;
  title: string | null;
  content: string;
  category: string;
  status: string;
}

const READOUT_DRIFT_POST: ForumPostDouble = {
  id: "post-1",
  number: 42,
  title: "Readout drift",
  content: "Body",
  category: "question",
  status: "open",
};
/** The threads the forum search returns for a query. */
export const mockForumPosts = vi.fn((_query: string | undefined) => [READOUT_DRIFT_POST]);

/** Restores every double to its default; call from `afterEach`. */
export function resetCommandPaletteDoubles(): void {
  vi.clearAllMocks();
  mockCanEdit.mockImplementation(() => false);
  mockProjects.mockImplementation(() => DEFAULT_PROJECTS);
  mockProjectId.mockImplementation(() => "project-1");
  mockChips.mockImplementation(() => DEFAULT_CHIPS);
  localStorage.clear();
  mockForumPosts.mockImplementation(() => [READOUT_DRIFT_POST]);
  window.history.replaceState({}, "", "/inbox");
}

interface QueryOptions {
  query?: { enabled?: boolean };
}

/** A query hook result; `enabled: false` returns no data, as TanStack Query would. */
function queryResult<T>(options: QueryOptions | undefined, data: T) {
  const enabled = options?.query?.enabled ?? true;
  return { data: enabled ? { data } : undefined, isLoading: false };
}

export const mockModules = {
  "@/hooks/useMetricsConfig": {
    useMetricsConfig: () => ({
      qubitMetrics: [{ key: "t1", title: "T1" }],
      couplingMetrics: [{ key: "zx90_gate_fidelity", title: "ZX90 Gate Fidelity" }],
    }),
  },
  "@/client/task-file/task-file": {
    useGetTaskFileSettings: (options: QueryOptions) =>
      queryResult(options, { default_backend: "qubex" }),
    useListTaskInfo: (params: { backend: string }, options: QueryOptions) => {
      taskInfoRequests(params, options.query?.enabled);
      return queryResult(options, {
        tasks: [{ name: "CheckRabi", task_type: "qubit", file_path: "one_qubit/check_rabi.py" }],
      });
    },
  },
  "@/client/flow/flow": {
    useListFlows: (_params: unknown, options: QueryOptions) => {
      flowRequests(options.query?.enabled);
      return queryResult(options, {
        flows: [{ name: "daily cal", description: "Daily", folder: "daily", tags: ["t1"] }],
      });
    },
  },
  "@/client/task/task": {
    useListTaskKnowledge: (options: QueryOptions) => {
      knowledgeRequests(options.query?.enabled);
      return queryResult(options, {
        items: [{ name: "CheckT1", category: "coherence", summary: "Measure T1" }],
      });
    },
  },
  "@/client/dashboard/dashboard": {
    useListDashboards: (options: QueryOptions) => {
      dashboardRequests(options.query?.enabled);
      return queryResult(options, {
        dashboards: [
          { dashboard_id: "dash/1", name: "Fridge health", description: "", owner_username: "a" },
        ],
      });
    },
  },
  "@/client/forum/forum": {
    useListForumPosts: (params: { q?: string }, options: QueryOptions) => {
      forumRequests(params);
      return queryResult(options, { posts: mockForumPosts(params.q) });
    },
  },
  "@/client/calibration-session/calibration-session": {
    useListCalibrationSessions: (params: Record<string, unknown>, options: QueryOptions) => {
      sessionRequests(params);
      return queryResult(options, {
        items: [
          {
            calibration_session_id: "session-1",
            objective: "Retune Q3",
            chip_id: "64Qv3",
            status: "active",
            created_by: "alice",
          },
        ],
      });
    },
  },
  "@/client/chip/chip": {
    useListChips: (options: QueryOptions) => {
      chipRequests(options.query?.enabled);
      return queryResult(options, { chips: mockChips() });
    },
  },
  "@/client/execution/execution": {
    useListExecutions: (params: { chip_id: string }, options: QueryOptions) => {
      executionRequests(params, options.query?.enabled);
      return queryResult(options, {
        executions: [
          { execution_id: "exec-1", name: "Morning run", status: "completed", tags: [] },
        ],
      });
    },
  },
  "@/contexts/AuthContext": {
    useAuth: () => ({ user: { system_role: "user" } }),
  },
  "@/contexts/ProjectContext": {
    useProject: () => ({
      canEdit: mockCanEdit(),
      projectId: mockProjectId(),
      projects: mockProjects(),
      switchProject,
    }),
  },
  "@/contexts/ChatDockContext": {
    useChatDock: () => ({ openGeneralChat }),
  },
  "@/contexts/ThemeContext": {
    useTheme: () => ({ theme: "light", setTheme }),
  },
  "@/components/ui/Toast": {
    useToast: () => ({ success, error }),
  },
};

/**
 * Presses `Mod+K` (Ctrl in tests, which pin a non-Mac platform) on the focused element, so it
 * bubbles to the document listener TanStack Hotkeys uses, as a real key press does.
 */
export function pressModK(init: KeyboardEventInit = {}): void {
  fireEvent.keyDown(document.activeElement ?? document.body, {
    key: "k",
    ctrlKey: true,
    bubbles: true,
    ...init,
  });
}

export function openPalette(init: KeyboardEventInit = {}): HTMLInputElement {
  pressModK(init);
  const input = screen.getByRole("combobox", { name: "QDash navigation" });
  if (!(input instanceof HTMLInputElement)) throw new Error("The palette input is not an input");
  return input;
}

export function type(input: HTMLElement, value: string): void {
  fireEvent.change(input, { target: { value } });
}

/** The remove button of the scope chip with this label, or null when the chip is absent. */
export function chip(label: string): HTMLElement | null {
  return screen.queryByRole("button", { name: `Remove ${label} scope` });
}

import { act, cleanup, render, screen } from "@testing-library/react";
import { withNuqsTestingAdapter, type UrlUpdateEvent } from "nuqs/adapters/testing";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ChipPageContent } from "@/components/features/chip/ChipPageContent";

type Chip = {
  chip_id: string;
  installed_at?: string;
  activity_status?: string;
};

const mocks = vi.hoisted(() => ({
  /** The project the app works in; requests carry it. */
  projectId: "project-2" as string | null,
  /** The query string Next reports, which names the project of the URL. */
  search: "project=project-2",
  /** The current project's chip list; undefined while it loads. */
  chips: undefined as Chip[] | undefined,
  chipsFetching: false,
  leavingForGuide: false,
  chipRequests: [] as { chipId: string; enabled: boolean }[],
  muxRequests: [] as { chipId: string; enabled: boolean }[],
  /** Tasks the task-files API lists; undefined while it loads. */
  tasks: undefined as { name: string; task_type: string }[] | undefined,
  hasMux: true,
}));

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(mocks.search),
}));

vi.mock("@/contexts/ProjectContext", () => ({
  useProject: () => ({ canEdit: true, projectId: mocks.projectId }),
}));

vi.mock("@/client/chip/chip", () => ({
  useListChips: () => ({
    data: mocks.chips === undefined ? undefined : { data: { chips: mocks.chips } },
    isLoading: mocks.chips === undefined,
    isFetching: mocks.chips === undefined || mocks.chipsFetching,
  }),
  useGetChip: (chipId: string, options?: { query?: { enabled?: boolean } }) => {
    mocks.chipRequests.push({ chipId, enabled: options?.query?.enabled ?? true });
    return { data: undefined };
  },
  useListChipMuxes: (chipId: string, options?: { query?: { enabled?: boolean } }) => {
    mocks.muxRequests.push({ chipId, enabled: options?.query?.enabled ?? true });
    return { data: undefined, isLoading: false, isError: false };
  },
}));

vi.mock("@/client/task-file/task-file", () => ({
  useListTaskInfo: () => ({
    data: mocks.tasks === undefined ? undefined : { data: { tasks: mocks.tasks } },
  }),
  useGetTaskFileSettings: () => ({ data: undefined }),
}));

vi.mock("@/components/features/first-calibration/useChipPageJourney", () => ({
  useChipPageJourney: () => ({
    adoptsCreatedChip: false,
    leavingForGuide: mocks.leavingForGuide,
    captureCreateSubmission: vi.fn(),
    onChipCreated: () => "stay",
    onCreateChipClosed: vi.fn(),
  }),
}));

vi.mock("@/hooks/useQubitTaskResults", () => ({
  useQubitTaskResults: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useCouplingTaskResults", () => ({
  useCouplingTaskResults: () => ({ data: undefined }),
}));
vi.mock("@/hooks/useDateNavigation", () => ({
  useDateNavigation: () => ({
    navigateToPreviousDay: vi.fn(),
    navigateToNextDay: vi.fn(),
    canNavigatePrevious: false,
    canNavigateNext: false,
    formatDate: (date: string) => date,
  }),
}));
vi.mock("@/hooks/useTopologyConfig", () => ({
  chipTopologyId: () => "",
  useTopologyConfig: () => ({ hasMux: mocks.hasMux }),
}));

// The page's children are out of scope; the selector shows which chip the page uses.
vi.mock("@/components/selectors/ChipSelector", () => ({
  ChipSelector: ({ selectedChip }: { selectedChip: string }) => (
    <p data-testid="page-chip">{selectedChip || "none"}</p>
  ),
}));
vi.mock("@/components/selectors/CooldownSelector", () => ({ CooldownSelector: () => null }));
vi.mock("@/components/selectors/TaskSelector", () => ({ TaskSelector: () => null }));
vi.mock("@/components/ui/TimeRangeSelector", () => ({ TimeRangeSelector: () => null }));
vi.mock("@/components/ui/Skeleton/PageSkeletons", () => ({
  ChipPageSkeleton: () => <p data-testid="page-chip">loading</p>,
}));
vi.mock("@/components/features/chip/QubitGrid", () => ({
  QubitGrid: () => <p data-testid="qubit-grid" />,
}));
vi.mock("@/components/features/chip/CouplingGrid", () => ({
  CouplingGrid: () => null,
}));
vi.mock("@/components/features/chip/ChipManageModal", () => ({
  ChipManageModal: () => null,
}));
vi.mock("@/components/features/chip/modals/CreateChipModal", () => ({
  CreateChipModal: () => null,
}));
vi.mock("@/components/features/chip/modals/TaskDetailModal", () => ({
  TaskDetailModal: () => null,
}));
vi.mock("@/components/charts/TaskFigure", () => ({ TaskFigure: () => null }));
vi.mock("@/components/features/evaluations/EvaluationRequestModal", () => ({
  EvaluationRequestModal: () => null,
  evaluationTargets: () => [],
}));

const PROJECT_2_CHIPS: Chip[] = [
  { chip_id: "older", installed_at: "2026-01-01T00:00:00Z" },
  { chip_id: "newest", installed_at: "2026-06-01T00:00:00Z" },
];

let urlUpdates: UrlUpdateEvent[] = [];

function renderPage(searchParams: string) {
  const tree = () => <ChipPageContent />;
  const wrapper = withNuqsTestingAdapter({
    searchParams,
    hasMemory: true,
    onUrlUpdate: (event) => urlUpdates.push(event),
  });
  const view = render(tree(), { wrapper });
  return { rerender: () => view.rerender(tree()) };
}

/** The chip param of the last URL update, or undefined when the page wrote none. */
function lastChipWritten(): string | null | undefined {
  const last = urlUpdates[urlUpdates.length - 1];
  return last ? last.searchParams.get("chip") : undefined;
}

function requestedChips(requests: { chipId: string; enabled: boolean }[]): string[] {
  return requests.filter((request) => request.enabled).map((request) => request.chipId);
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

describe("ChipPageContent chip of the current project", () => {
  beforeEach(() => {
    mocks.projectId = "project-2";
    mocks.search = "project=project-2";
    mocks.chips = PROJECT_2_CHIPS;
    mocks.chipsFetching = false;
    mocks.leavingForGuide = false;
    mocks.chipRequests = [];
    mocks.muxRequests = [];
    mocks.tasks = undefined;
    mocks.hasMux = true;
    urlUpdates = [];
  });

  afterEach(() => {
    cleanup();
  });

  it("keeps a deep link to a chip of the project and loads it", async () => {
    renderPage("project=project-2&chip=older&date=20261101");
    await flush();
    expect(urlUpdates.some((event) => event.searchParams.has("chip"))).toBe(false);
    expect(screen.getByTestId("page-chip").textContent).toBe("older");
    expect(requestedChips(mocks.chipRequests)).toEqual(expect.arrayContaining(["older"]));
  });

  it("replaces a chip the project does not have with its most recent chip, never asking for the old one", async () => {
    renderPage("project=project-2&chip=from-project-1&view=2q");
    await flush();
    expect(lastChipWritten()).toBe("newest");
    // Only the chip param changes; other filters stay.
    expect(urlUpdates[urlUpdates.length - 1]?.searchParams.get("view")).toBe("2q");
    expect(screen.getByTestId("page-chip").textContent).toBe("newest");
    expect(requestedChips(mocks.chipRequests)).not.toContain("from-project-1");
    expect(requestedChips(mocks.muxRequests)).not.toContain("from-project-1");
    // An empty chip id is never sent either.
    expect(requestedChips(mocks.chipRequests)).not.toContain("");
    expect(requestedChips(mocks.muxRequests)).not.toContain("");
  });

  it("drops the chip param in a project without chips", async () => {
    mocks.chips = [];
    renderPage("project=project-2&chip=from-project-1");
    await flush();
    expect(lastChipWritten()).toBeNull();
    expect(requestedChips(mocks.chipRequests)).toEqual([]);
  });

  it("asks for a chip id both projects use only after the new project's list holds it", async () => {
    // Right after the switch the list of project 2 has not answered.
    mocks.chips = undefined;
    const page = renderPage("project=project-2&chip=shared");
    await flush();
    expect(requestedChips(mocks.chipRequests)).toEqual([]);
    expect(urlUpdates).toEqual([]);

    mocks.chips = [{ chip_id: "shared" }, ...PROJECT_2_CHIPS];
    page.rerender();
    await flush();
    expect(requestedChips(mocks.chipRequests)).toEqual(expect.arrayContaining(["shared"]));
    expect(urlUpdates.some((event) => event.searchParams.has("chip"))).toBe(false);
  });

  it("keeps a chip just created while the list refetches", async () => {
    mocks.chipsFetching = true;
    const page = renderPage("project=project-2&chip=created");
    await flush();
    expect(urlUpdates).toEqual([]);
    expect(requestedChips(mocks.chipRequests)).toEqual([]);

    mocks.chipsFetching = false;
    mocks.chips = [...PROJECT_2_CHIPS, { chip_id: "created" }];
    page.rerender();
    await flush();
    expect(urlUpdates).toEqual([]);
    expect(screen.getByTestId("page-chip").textContent).toBe("created");
  });

  it("leaves the chip alone while Back restores another project's entry", async () => {
    // The URL already names project 1 again; the list on screen is still project 2's.
    mocks.search = "project=project-1";
    renderPage("project=project-1&chip=from-project-1");
    await flush();
    expect(urlUpdates).toEqual([]);
    expect(requestedChips(mocks.chipRequests)).toEqual([]);
  });

  it("does not write the Chip page URL while the guide leaves for the editor", async () => {
    mocks.leavingForGuide = true;
    renderPage("project=project-2");
    await flush();
    expect(urlUpdates).toEqual([]);
  });

  it("selects the most recent chip when the URL names none", async () => {
    renderPage("project=project-2");
    await flush();
    expect(lastChipWritten()).toBe("newest");
  });
});

describe("ChipPageContent task of the 1q view", () => {
  const QUBIT_TASKS = [
    { name: "CheckRabi", task_type: "qubit" },
    { name: "CheckT1", task_type: "qubit" },
  ];
  const COUPLING_TASKS = [{ name: "CheckBellState", task_type: "coupling" }];

  beforeEach(() => {
    mocks.projectId = "project-2";
    mocks.search = "project=project-2";
    mocks.chips = PROJECT_2_CHIPS;
    mocks.chipsFetching = false;
    mocks.leavingForGuide = false;
    mocks.chipRequests = [];
    mocks.muxRequests = [];
    mocks.tasks = [...QUBIT_TASKS, ...COUPLING_TASKS];
    // The chip has no MUXes, so the MUX view falls back to 1q.
    mocks.hasMux = false;
    urlUpdates = [];
  });

  afterEach(() => {
    cleanup();
  });

  /** The task param of the last URL update, or undefined when the page wrote none. */
  function lastTaskWritten(): string | null | undefined {
    const last = urlUpdates[urlUpdates.length - 1];
    return last ? last.searchParams.get("task") : undefined;
  }

  it("replaces a coupling task left from the 2q view with CheckRabi", async () => {
    renderPage("project=project-2&chip=newest&view=mux&task=CheckBellState");
    await flush();
    // CheckRabi is the URL default, so the task param is removed.
    expect(lastTaskWritten()).toBeNull();
  });

  it("falls back to the first qubit task when CheckRabi is not listed", async () => {
    mocks.tasks = [{ name: "CheckT1", task_type: "qubit" }, ...COUPLING_TASKS];
    renderPage("project=project-2&chip=newest&view=mux&task=CheckBellState");
    await flush();
    expect(lastTaskWritten()).toBe("CheckT1");
  });

  it("keeps a qubit task that is valid for the 1q view", async () => {
    renderPage("project=project-2&chip=newest&view=mux&task=CheckT1");
    await flush();
    expect(urlUpdates.some((event) => event.searchParams.get("task") !== "CheckT1")).toBe(false);
  });
});

describe("ChipPageContent MUX summary", () => {
  beforeEach(() => {
    mocks.projectId = "project-2";
    mocks.search = "project=project-2";
    mocks.chips = PROJECT_2_CHIPS;
    mocks.chipsFetching = false;
    mocks.leavingForGuide = false;
    mocks.chipRequests = [];
    mocks.muxRequests = [];
    mocks.tasks = undefined;
    mocks.hasMux = true;
    urlUpdates = [];
  });

  afterEach(() => {
    cleanup();
  });

  it("does not fetch MUXes for the qubit view and shows the grid without them", async () => {
    renderPage("project=project-2&chip=newest&view=1q");
    await flush();
    expect(requestedChips(mocks.muxRequests)).toEqual([]);
    expect(screen.getByTestId("qubit-grid")).toBeTruthy();
  });

  it("fetches MUXes only for the MUX view", async () => {
    renderPage("project=project-2&chip=newest&view=mux");
    await flush();
    expect(requestedChips(mocks.muxRequests)).toEqual(expect.arrayContaining(["newest"]));
    expect(screen.queryByTestId("qubit-grid")).toBeNull();
  });
});

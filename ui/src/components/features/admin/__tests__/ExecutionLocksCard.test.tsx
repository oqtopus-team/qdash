import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ExecutionLocksCard } from "@/components/features/admin/ExecutionLocksCard";
import type {
  AdminExecutionLockItem,
  ForceReleaseExecutionLockResponse,
  ReconcileExecutionLockResponse,
} from "@/schemas";
import { expectNoA11yViolations } from "@/test/a11y";

type MutationOptions<T> = {
  mutation?: { onSuccess?: (response: { data: T }) => void; onSettled?: () => unknown };
};

const mocks = vi.hoisted(() => ({
  locks: [] as AdminExecutionLockItem[],
  invalidateQueries: vi.fn(),
  reconcile: vi.fn(),
  release: vi.fn(),
  reconcileOptions: undefined as MutationOptions<ReconcileExecutionLockResponse> | undefined,
  releaseOptions: undefined as MutationOptions<ForceReleaseExecutionLockResponse> | undefined,
  toast: { success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() },
}));

vi.mock("@tanstack/react-query", () => ({
  useQueryClient: () => ({ invalidateQueries: mocks.invalidateQueries }),
}));

vi.mock("@/client/admin/admin", () => ({
  getListAdminExecutionLocksQueryKey: () => ["admin-execution-locks"],
  useListAdminExecutionLocks: () => ({
    data: { data: { locks: mocks.locks, total: mocks.locks.length } },
    isError: false,
    isLoading: false,
    isFetching: false,
    refetch: vi.fn(),
  }),
  useReconcileAdminExecutionLock: (options: typeof mocks.reconcileOptions) => {
    mocks.reconcileOptions = options;
    return { mutate: mocks.reconcile, isPending: false };
  },
  useForceReleaseAdminExecutionLock: (options: typeof mocks.releaseOptions) => {
    mocks.releaseOptions = options;
    return { mutate: mocks.release, isPending: false };
  },
}));

vi.mock("@/client/execution/execution", () => ({
  getGetExecutionLockStatusQueryKey: () => ["execution-lock-status"],
}));

vi.mock("@/components/ui/Toast", () => ({ useToast: () => mocks.toast }));

const lockedProject: AdminExecutionLockItem = {
  project_id: "proj-1",
  project_name: "Lab A",
  locked: true,
  execution_id: "exec-1",
  updated_at: "2026-12-01T00:00:00Z",
  claims: [
    {
      execution_id: "exec-1",
      chip_id: "chip-1",
      resources: ["Q00", "Q01"],
      exclusive: true,
      claimed_at: "2026-12-01T00:00:00Z",
    },
  ],
  open_executions: [
    {
      execution_id: "exec-1",
      name: "CalibrationFlow",
      chip_id: "chip-1",
      status: "running",
      start_at: "2026-12-01T00:00:00Z",
      flow_run_id: "flow-uuid-1",
    },
  ],
};

describe("ExecutionLocksCard", () => {
  afterEach(() => {
    cleanup();
    vi.clearAllMocks();
    mocks.locks = [];
  });

  it("shows an empty state when no lock is held", async () => {
    render(<ExecutionLocksCard />);

    expect(screen.getByText("No execution locks are held")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("lists locked projects with their claims and open executions", async () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    expect(screen.getByRole("heading", { name: "Lab A" })).toBeTruthy();
    expect(screen.getByText("Exclusive")).toBeTruthy();
    expect(screen.getByText(/Q00, Q01/)).toBeTruthy();
    expect(screen.getByText("CalibrationFlow")).toBeTruthy();
    expect(screen.getByText("running")).toBeTruthy();
    expect(screen.getByText("flow-uuid-1")).toBeTruthy();
    await expectNoA11yViolations();
  });

  it("reconciles a project and reports the result", () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    fireEvent.click(screen.getByRole("button", { name: "Reconcile" }));
    expect(mocks.reconcile).toHaveBeenCalledWith({ projectId: "proj-1" });

    mocks.reconcileOptions?.mutation?.onSuccess?.({
      data: { project_id: "proj-1", locked: false, remaining_claim_count: 0 },
    });
    mocks.reconcileOptions?.mutation?.onSettled?.();
    expect(mocks.toast.success).toHaveBeenCalledWith(
      "Execution lock of proj-1 released by reconciliation",
    );
    expect(mocks.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ["admin-execution-locks"],
    });
  });

  it("reports a lock still held after reconciliation without guessing why", () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    mocks.reconcileOptions?.mutation?.onSuccess?.({
      data: { project_id: "proj-1", locked: true, remaining_claim_count: 2 },
    });

    expect(mocks.toast.info).toHaveBeenCalledWith(
      "Execution lock of proj-1 is still held with 2 claim(s) remaining",
    );
    expect(mocks.toast.success).not.toHaveBeenCalled();
  });

  it("reports a lock still held after force release ahead of its warnings", () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    act(() => {
      mocks.releaseOptions?.mutation?.onSuccess?.({
        data: {
          project_id: "proj-1",
          released: false,
          cancelled_flow_run_ids: [],
          closed_execution_ids: [],
          warnings: ["Prefect could not be reached"],
        },
      });
    });

    expect(mocks.toast.error).toHaveBeenCalledWith(
      "Execution lock of proj-1 is still held (0 execution(s) failed, 0 flow run(s) cancelled)",
      expect.objectContaining({ description: "Prefect could not be reached" }),
    );
    expect(mocks.toast.warning).not.toHaveBeenCalled();
    expect(mocks.toast.success).not.toHaveBeenCalled();
  });

  it("confirms a project-wide force release and surfaces Prefect warnings", async () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    fireEvent.click(
      screen.getByRole("button", { name: "Force release the execution lock of Lab A" }),
    );
    const dialog = screen.getByRole("dialog");
    expect(within(dialog).getByText(/hardware control is still physically running/)).toBeTruthy();
    expect(within(dialog).getByText(/marked failed/)).toBeTruthy();
    await expectNoA11yViolations();

    fireEvent.click(within(dialog).getByRole("button", { name: "Force release" }));
    expect(mocks.release).toHaveBeenCalledWith({
      projectId: "proj-1",
      data: { execution_id: null },
    });

    act(() => {
      mocks.releaseOptions?.mutation?.onSuccess?.({
        data: {
          project_id: "proj-1",
          released: true,
          cancelled_flow_run_ids: [],
          closed_execution_ids: ["exec-1"],
          warnings: ["Prefect could not be reached"],
        },
      });
      mocks.releaseOptions?.mutation?.onSettled?.();
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(mocks.toast.warning).toHaveBeenCalledWith(
      "Lock released with warnings (1 execution(s) failed, 0 flow run(s) cancelled)",
      expect.objectContaining({ description: "Prefect could not be reached" }),
    );
    expect(mocks.invalidateQueries).toHaveBeenCalledWith({
      queryKey: ["execution-lock-status"],
    });
  });

  it("releases a single claim", () => {
    mocks.locks = [lockedProject];
    render(<ExecutionLocksCard />);

    fireEvent.click(screen.getByRole("button", { name: "Release claim exec-1" }));
    fireEvent.click(
      within(screen.getByRole("dialog")).getByRole("button", { name: "Force release" }),
    );

    expect(mocks.release).toHaveBeenCalledWith({
      projectId: "proj-1",
      data: { execution_id: "exec-1" },
    });
  });
});

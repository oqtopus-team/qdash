import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, renderHook } from "@testing-library/react";
import { AxiosError, AxiosHeaders } from "axios";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import type { FileWorkspace, GitWorkspaceStatus } from "@/lib/fileWorkspace";

import { useGitWorkspace } from "../useGitWorkspace";

vi.mock("@/components/ui/Toast", () => ({
  useToast: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn(), info: vi.fn() }),
}));

const HEALTHY: GitWorkspaceStatus = { is_git_repo: true, branch: "main", commit: "b4023c48" };

function notFound() {
  const config = { headers: new AxiosHeaders() };
  return new AxiosError("Request failed with status code 404", "ERR_BAD_REQUEST", config, null, {
    status: 404,
    statusText: "Not Found",
    headers: {},
    config,
    data: { detail: "Not Found" },
  });
}

function makeWorkspace(getGitStatus: FileWorkspace["getGitStatus"]): FileWorkspace {
  return {
    key: "config",
    title: "Config Files",
    editorPath: "/config",
    defaultCommitMessage: "Update config files from UI",
    seedImport: false,
    bulkDownload: false,
    getTree: vi.fn(async () => []),
    getContent: vi.fn(),
    getImage: vi.fn(),
    saveContent: vi.fn(),
    getGitStatus,
    pull: vi.fn(async () => ({ success: true, commit: "c0ffee00" })),
    push: vi.fn(),
  };
}

// The app's QueryClient defaults (retries on), so the hook's own retry policy is what runs.
function renderGitWorkspace(workspace: FileWorkspace) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: 15_000 } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
  return renderHook(() => useGitWorkspace(workspace), { wrapper });
}

const advance = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe("useGitWorkspace status polling", () => {
  it("neither retries nor polls a workspace that answers 404", async () => {
    const getGitStatus = vi.fn(async () => {
      throw notFound();
    });
    renderGitWorkspace(makeWorkspace(getGitStatus));

    await advance(60_000);
    expect(getGitStatus).toHaveBeenCalledTimes(1);
  });

  it("polls a healthy workspace every 10 seconds", async () => {
    const getGitStatus = vi.fn(async () => HEALTHY);
    const { result } = renderGitWorkspace(makeWorkspace(getGitStatus));

    await advance(0);
    expect(result.current.status).toEqual(HEALTHY);
    expect(getGitStatus).toHaveBeenCalledTimes(1);

    await advance(10_000);
    expect(getGitStatus).toHaveBeenCalledTimes(2);
    await advance(10_000);
    expect(getGitStatus).toHaveBeenCalledTimes(3);
  });

  it("recovers on a pull and then resumes polling", async () => {
    const getGitStatus = vi.fn<FileWorkspace["getGitStatus"]>(async () => {
      throw notFound();
    });
    const workspace = makeWorkspace(getGitStatus);
    const { result } = renderGitWorkspace(workspace);

    await advance(30_000);
    expect(getGitStatus).toHaveBeenCalledTimes(1);

    getGitStatus.mockImplementation(async () => HEALTHY);
    act(() => result.current.pull());
    await advance(0);
    expect(workspace.pull).toHaveBeenCalledTimes(1);
    expect(getGitStatus).toHaveBeenCalledTimes(2);
    expect(result.current.status).toEqual(HEALTHY);

    await advance(10_000);
    expect(getGitStatus).toHaveBeenCalledTimes(3);
  });
});

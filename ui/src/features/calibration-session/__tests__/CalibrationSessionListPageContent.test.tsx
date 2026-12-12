import axios from "axios";
import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { CalibrationSessionListPageContent } from "@/features/calibration-session/CalibrationSessionListPageContent";
import {
  SESSION_LIST_SEARCH_DEFAULTS,
  sessionListSearchSchema,
} from "@/hooks/url-state/useCalibrationSessionListUrlState";
import { renderAtRoute } from "@/test/router";

const state = vi.hoisted(() => ({
  linked: { status: "ready", projectId: "lab-a" } as Record<string, string>,
  response: null as null | Record<string, unknown>,
  isError: false,
  isLoading: false,
  calls: [] as Array<{ params: Record<string, unknown>; project: unknown; enabled: boolean }>,
}));

vi.mock("@/features/agent-session/useLinkedProject", () => ({
  useLinkedProject: () => state.linked,
  projectRequest: (projectId: string) => ({ headers: { "X-Project-Id": projectId } }),
}));
vi.mock("@/client/calibration-session/calibration-session", () => ({
  getListCalibrationSessionsQueryKey: (params: unknown) => ["/calibration-sessions", params],
  useListCalibrationSessions: (
    params: Record<string, unknown>,
    options: {
      query: { enabled: boolean };
      request?: { headers?: Record<string, string>; paramsSerializer?: { indexes: null } };
    },
  ) => {
    if (params.status) {
      const uri = axios.getUri({
        url: "/calibration-sessions",
        params,
        paramsSerializer: options.request?.paramsSerializer,
      });
      expect(uri).toContain("status=closed");
      expect(uri).not.toContain("status%5B%5D");
    }
    state.calls.push({
      params,
      project: options.request?.headers?.["X-Project-Id"],
      enabled: options.query.enabled,
    });
    return {
      data: state.response ? { data: state.response } : undefined,
      isLoading: state.isLoading,
      isError: state.isError,
      error: null,
    };
  },
}));

const SESSION = {
  calibration_session_id: "cs-1",
  project_id: "lab-a",
  chip_id: "64Qv3",
  objective: "Bring up qubits 0 and 1",
  created_by: "alice",
  status: "open",
  created_at: "2026-11-23T00:00:00Z",
  updated_at: "2026-11-23T00:00:00Z",
};

/** The params of the latest list request. */
const lastParams = () => state.calls[state.calls.length - 1]?.params;

function renderPage(searchParams = "") {
  return renderAtRoute(<CalibrationSessionListPageContent />, {
    url: searchParams ? `/calibration-sessions?${searchParams}` : "/calibration-sessions",
    path: "/calibration-sessions/",
    validateSearch: sessionListSearchSchema,
    searchDefaults: SESSION_LIST_SEARCH_DEFAULTS,
  });
}

afterEach(cleanup);
beforeEach(() => {
  state.linked = { status: "ready", projectId: "lab-a" };
  state.response = { items: [SESSION], total: 1, skip: 0, has_more: false };
  state.isError = false;
  state.isLoading = false;
  state.calls = [];
});

describe("CalibrationSessionListPageContent", () => {
  it("lists objectives linked to their page in the project it was read from", async () => {
    await renderPage();
    expect(state.calls[0]).toEqual({
      params: { limit: 20, skip: 0 },
      project: "lab-a",
      enabled: true,
    });
    const link = screen.getByRole("link", { name: "Bring up qubits 0 and 1" });
    expect(link.getAttribute("href")).toBe("/calibration-sessions/cs-1?project=lab-a");
    const row = within(link.closest("li") as HTMLElement);
    expect(row.getByText("Open")).toBeTruthy();
    // The row names its creator and chip the way execution cards name theirs.
    expect(row.getByText("@alice")).toBeTruthy();
    expect(row.getByText("Chip 64Qv3")).toBeTruthy();
    expect(screen.queryByRole("navigation", { name: "Pages" })).toBeNull();
  });

  it("filters by status, creator, and the chip the Execution page linked", async () => {
    const { urlUpdates } = await renderPage("chip=64Qv3&page=3");
    expect(lastParams()).toEqual({ limit: 20, skip: 40, chip_id: "64Qv3" });
    fireEvent.click(screen.getByRole("tab", { name: "Closed" }));
    await waitFor(() =>
      expect(lastParams()).toEqual({
        limit: 20,
        skip: 0,
        status: ["closed"],
        chip_id: "64Qv3",
      }),
    );
    // A filter returns to the first page and replaces the history entry, as nuqs did.
    expect(urlUpdates[urlUpdates.length - 1]).toEqual({
      searchStr: "?chip=64Qv3&status=closed",
      history: "replace",
    });
    fireEvent.click(screen.getByRole("checkbox", { name: "Only mine" }));
    await waitFor(() => expect(lastParams()).toMatchObject({ mine: true }));
    fireEvent.click(screen.getByRole("button", { name: "Show every chip" }));
    await waitFor(() => expect(lastParams()).not.toHaveProperty("chip_id"));
    fireEvent.click(screen.getByRole("tab", { name: "All" }));
    await waitFor(() =>
      expect(urlUpdates[urlUpdates.length - 1]).toEqual({
        searchStr: "?mine=true",
        history: "replace",
      }),
    );
  });

  it("filters by origin and marks the sessions QDash created for single runs", async () => {
    state.response = {
      items: [{ ...SESSION, calibration_session_id: "cs-auto-1", origin: "automatic" }],
      total: 1,
      skip: 0,
      has_more: false,
    };
    await renderPage();
    const row = screen.getByRole("link", { name: "Bring up qubits 0 and 1" }).closest("li");
    expect(within(row as HTMLElement).getByText("Automatic")).toBeTruthy();
    fireEvent.change(screen.getByRole("combobox", { name: "Origin" }), {
      target: { value: "automatic" },
    });
    await waitFor(() => expect(lastParams()).toMatchObject({ origin: ["automatic"] }));
    fireEvent.change(screen.getByRole("combobox", { name: "Origin" }), {
      target: { value: "all" },
    });
    await waitFor(() => expect(lastParams()).not.toHaveProperty("origin"));
  });

  it("pages with the server's has_more", async () => {
    state.response = { items: [SESSION], total: 1, skip: 0, has_more: true };
    const { urlUpdates } = await renderPage();
    const pages = screen.getByRole("navigation", { name: "Pages" });
    expect(within(pages).getByRole("button", { name: "Previous" }).hasAttribute("disabled")).toBe(
      true,
    );
    fireEvent.click(within(pages).getByRole("button", { name: "Next" }));
    await waitFor(() => expect(lastParams()).toMatchObject({ skip: 20 }));
    expect(urlUpdates[urlUpdates.length - 1]).toEqual({ searchStr: "?page=2", history: "replace" });
    fireEvent.click(within(pages).getByRole("button", { name: "Previous" }));
    await waitFor(() => expect(lastParams()).toMatchObject({ skip: 0 }));
    expect(urlUpdates[urlUpdates.length - 1]).toEqual({ searchStr: "", history: "replace" });
  });

  it("names the empty, failed, and inaccessible states without a request for another project", async () => {
    state.response = { items: [], total: 0, skip: 0, has_more: false };
    await renderPage();
    expect(screen.getByText("No calibration sessions")).toBeTruthy();
    cleanup();
    state.isError = true;
    state.response = null;
    await renderPage();
    expect(screen.getByRole("alert").textContent).toContain("could not be loaded");
    cleanup();
    state.calls = [];
    state.linked = { status: "unavailable", projectId: "lab-z" };
    await renderPage();
    expect(screen.getByRole("alert").textContent).toContain("project lab-z");
    expect(state.calls.every((call) => !call.enabled)).toBe(true);
    // The view switch does not pin a project the account cannot open.
    const views = screen.getByRole("navigation", { name: "Execution views" });
    expect(within(views).getByRole("link", { name: "Executions" }).getAttribute("href")).toBe(
      "/execution",
    );
  });

  it("is the Execution area's session view, switching to Executions on the same chip", async () => {
    await renderPage("chip=64Qv3&status=closed");
    expect(screen.getByRole("heading", { level: 1, name: "Execution" })).toBeTruthy();
    const views = screen.getByRole("navigation", { name: "Execution views" });
    const sessions = within(views).getByRole("link", { name: "Calibration sessions" });
    const executions = within(views).getByRole("link", { name: "Executions" });
    expect(sessions.getAttribute("aria-current")).toBe("page");
    expect(executions.getAttribute("aria-current")).toBeNull();
    // Only the chip and project travel; the session status filter means nothing to Executions.
    expect(executions.getAttribute("href")).toBe("/execution?chip=64Qv3&project=lab-a");
  });

  it("links each session page with the list's filters and page, so it can link back", async () => {
    state.response = { items: [SESSION], total: 21, skip: 20, has_more: false };
    await renderPage("chip=64Qv3&status=closed&origin=manual&mine=true&page=2");
    expect(screen.getByRole("link", { name: "Bring up qubits 0 and 1" }).getAttribute("href")).toBe(
      "/calibration-sessions/cs-1?project=lab-a&chip=64Qv3&status=closed&origin=manual&mine=true&page=2",
    );
  });

  it("reads a list URL with values it does not know as the unfiltered list", async () => {
    await renderPage("status=bogus&origin=nope&page=abc");
    expect(lastParams()).toEqual({ limit: 20, skip: 0 });
    expect(screen.getByRole("link", { name: "Bring up qubits 0 and 1" }).getAttribute("href")).toBe(
      "/calibration-sessions/cs-1?project=lab-a",
    );
  });
});

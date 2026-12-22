// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";

import {
  buildAuthHeaders,
  getAccessToken,
  getProjectId,
  getStoredProjectId,
  setActiveProjectId,
} from "../session";

describe("session helpers", () => {
  beforeEach(() => {
    document.cookie = "access_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    localStorage.clear();
  });

  afterEach(() => {
    document.cookie = "access_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    setActiveProjectId(null);
    localStorage.clear();
  });

  it("reads the access token cookie", () => {
    document.cookie = "access_token=token-value; path=/";

    expect(getAccessToken()).toBe("token-value");
  });

  it("returns null when the access token cookie is missing", () => {
    expect(getAccessToken()).toBeNull();
  });

  it("starts from the project saved by the last tab", () => {
    localStorage.setItem("qdash_current_project_id", "project-1");

    expect(getProjectId()).toBe("project-1");
  });

  it("keeps this tab's project when another tab saves a different one", () => {
    setActiveProjectId("project-1");
    expect(getStoredProjectId()).toBe("project-1");

    localStorage.setItem("qdash_current_project_id", "project-2");

    expect(getProjectId()).toBe("project-1");
    expect(getStoredProjectId()).toBe("project-2");
  });

  it("forgets the tab's and the saved project together", () => {
    setActiveProjectId("project-1");
    setActiveProjectId(null);

    expect(getProjectId()).toBeNull();
    expect(getStoredProjectId()).toBeNull();
  });

  it("builds auth headers from token and project context", () => {
    document.cookie = "access_token=encoded%20token; path=/";
    localStorage.setItem("qdash_current_project_id", "project-1");

    expect(buildAuthHeaders()).toEqual({
      "Content-Type": "application/json",
      Authorization: "Bearer encoded token",
      "X-Project-Id": "project-1",
    });
  });
});

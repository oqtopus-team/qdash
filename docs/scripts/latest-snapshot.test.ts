import { describe, expect, test } from "bun:test";
import { rootPath, rootRedirects, versionAlternates, versionFolderRedirects } from "../src/lib/latest-snapshot";

const latest = new Set(["", "user-guide", "user-guide/old-name"]);

describe("rootPath", () => {
  test("keeps pages of the release, the API reference, and external URLs", () => {
    for (const path of ["/", "/user-guide/", "/user-guide/#start", "/api/", "/api/chips/", "https://example.com/x"]) {
      expect(rootPath(path, latest)).toBe(path);
    }
  });

  test("leads to develop for a page the release lacks", () => {
    expect(rootPath("/user-guide/new-name/#start", latest)).toBe("/develop/user-guide/new-name/#start");
    expect(rootPath("/user-guide/new-name/", null)).toBe("/user-guide/new-name/");
  });
});

test("rootRedirects never hides a page of the release or leads to a missing one", () => {
  const redirects = {
    "/user-guide/old-name": "/user-guide/new-name/",
    "/older-name": "/user-guide/new-name/",
    "/guide": "/user-guide/",
  };
  expect(rootRedirects(redirects, latest)).toEqual({
    "/older-name": "/develop/user-guide/new-name/",
    "/guide": "/user-guide/",
  });
  expect(rootRedirects(redirects, null)).toEqual(redirects);
});

test("versionFolderRedirects leads every page of the release to the root", () => {
  expect(versionFolderRedirects("v1.12", latest)).toEqual({
    "v1.12": "/",
    "v1.12/user-guide": "/user-guide/",
    "v1.12/user-guide/old-name": "/user-guide/old-name/",
  });
  expect(versionFolderRedirects("develop", null)).toEqual({});
});

test("versionAlternates links only pages that exist", () => {
  const table = versionAlternates([
    { version: "v1.12", collection: "docs", pages: new Set(["", "a", "removed"]) },
    { version: "develop", collection: "docs-develop", pages: new Set(["", "a", "new"]) },
    { version: "v1.11", collection: "docs-v1.11", pages: new Set(["a", "removed"]) },
  ]);
  expect(table["docs:a"].canonical).toBeNull();
  expect(table["docs:a"].alternates.map((ref) => ref.url)).toEqual(["/develop/a/", "/v1.11/a/"]);
  expect(table["docs-develop:index"].canonical?.url).toBe("/");
  expect(table["docs-develop:new"]).toMatchObject({ canonical: null, alternates: [] });
  expect(table["docs-v1.11:removed"].canonical?.url).toBe("/removed/");
  expect(table["docs:new"]).toBeUndefined();
});

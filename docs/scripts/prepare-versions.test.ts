import { describe, expect, test } from "bun:test";
import {
  parseMaxVersions,
  parseVersionOverride,
  rewriteDocsLinks,
  selectVersions,
  versionRoute,
  versionUrl,
} from "./prepare-versions";

const everyTag = () => true;

describe("selectVersions", () => {
  test("keeps the highest stable patch of each minor, newest first", () => {
    const tags = ["v1.12.0", "v1.12.10", "v1.12.2", "v1.13.0", "v1.9.4", "v1.10.1"];
    expect(selectVersions(tags, { max: 10, hasDocs: everyTag })).toEqual([
      { version: "v1.13", ref: "v1.13.0" },
      { version: "v1.12", ref: "v1.12.10" },
      { version: "v1.10", ref: "v1.10.1" },
      { version: "v1.9", ref: "v1.9.4" },
    ]);
  });

  test("ignores prerelease and malformed tags", () => {
    const tags = [
      "v1.13.0-rc.1",
      "v1.12.1",
      "v1.12.2-beta",
      "1.14.0",
      "v1.15",
      "release-v1.16.0",
      "v01.2.3",
      "v1.02.3",
      "v1.12.03",
    ];
    expect(selectVersions(tags, { max: 10, hasDocs: everyTag })).toEqual([
      { version: "v1.12", ref: "v1.12.1" },
    ]);
  });

  test("sorts by SemVer, not by string", () => {
    const tags = ["v2.0.0", "v1.9.0", "v10.1.0", "v1.10.0"];
    expect(selectVersions(tags, { max: 10, hasDocs: everyTag }).map((v) => v.version)).toEqual([
      "v10.1",
      "v2.0",
      "v1.10",
      "v1.9",
    ]);
  });

  test("caps the selection at max", () => {
    const tags = ["v1.10.0", "v1.11.0", "v1.12.0", "v1.13.0", "v1.14.0"];
    expect(selectVersions(tags, { max: 3, hasDocs: everyTag }).map((v) => v.version)).toEqual([
      "v1.14",
      "v1.13",
      "v1.12",
    ]);
    expect(selectVersions(tags, { max: 0, hasDocs: everyTag })).toEqual([]);
  });

  test("skips tags without Nimbus docs and fills the cap with older ones", () => {
    const withoutDocs = new Set(["v1.13.0", "v1.11.0"]);
    const tags = ["v1.10.0", "v1.11.0", "v1.12.0", "v1.13.0", "v1.14.0"];
    const selected = selectVersions(tags, { max: 3, hasDocs: (tag) => !withoutDocs.has(tag) });
    expect(selected.map((v) => v.ref)).toEqual(["v1.14.0", "v1.12.0", "v1.10.0"]);
  });
});

describe("parseVersionOverride", () => {
  test("reads version=ref pairs and bare tags in order", () => {
    expect(parseVersionOverride(" v1.12=HEAD , v1.11.3 ")).toEqual([
      { version: "v1.12", ref: "HEAD" },
      { version: "v1.11", ref: "v1.11.3" },
    ]);
  });

  test("an empty value selects no versions", () => {
    expect(parseVersionOverride("")).toEqual([]);
  });

  test("rejects bad labels, missing refs, and duplicates", () => {
    expect(() => parseVersionOverride("latest=HEAD")).toThrow(/must look like v1.12/);
    expect(() => parseVersionOverride("v1.12=")).toThrow(/has no ref/);
    expect(() => parseVersionOverride("v1.12=HEAD,v1.12.0")).toThrow(/listed twice/);
    expect(() => parseVersionOverride("main")).toThrow(/not <version>=<ref>/);
    expect(() => parseVersionOverride("v1.12=HEAD=typo")).toThrow(/exactly one "="/);
    expect(() => parseVersionOverride("v01.2.3")).toThrow(/not <version>=<ref>/);
    expect(() => parseVersionOverride("v01.2=HEAD")).toThrow(/must look like v1.12/);
  });
});

describe("parseMaxVersions", () => {
  test("defaults to 3 and accepts non-negative integers", () => {
    expect(parseMaxVersions(undefined)).toBe(3);
    expect(parseMaxVersions("")).toBe(3);
    expect(parseMaxVersions("0")).toBe(0);
    expect(parseMaxVersions("5")).toBe(5);
  });

  test("rejects other values", () => {
    for (const value of ["-1", "2.5", "three"]) {
      expect(() => parseMaxVersions(value)).toThrow(/non-negative integer/);
    }
  });
});

describe("versionUrl", () => {
  test("moves docs pages under the version", () => {
    expect(versionUrl("/user-guide/setup/", "v1.12")).toBe("/v1.12/user-guide/setup/");
    expect(versionUrl("/reference/x/#anchor", "v1.12")).toBe("/v1.12/reference/x/#anchor");
    expect(versionUrl("/", "v1.12")).toBe("/v1.12/");
  });

  test("leaves unversioned, external, asset, and versioned URLs alone", () => {
    for (const url of [
      "/api/",
      "/api/operations/list-chips/",
      "/qdash/images/guides/login.gif",
      "/v1.11/user-guide/",
      "/llms.txt",
      "//example.com/x",
      "https://example.com/x",
      "#anchor",
      "./relative/",
    ]) {
      expect(versionUrl(url, "v1.12")).toBe(url);
    }
  });
});

describe("rewriteDocsLinks", () => {
  test("rewrites Markdown links, reference definitions, and href attributes", () => {
    const source = [
      "See [setup](/user-guide/setup/) and [API](/api/).",
      "![Login](/qdash/images/guides/login.gif)",
      "[ref]: /developer-guide/architecture/",
      '<Card title="Use QDash" href="/user-guide/">',
      "<LinkButton href='/developer-guide/'>Dev</LinkButton>",
      '<Card href={"/user-guide/setup/"} />',
      "<Card href={ '/reference/' } />",
      '<Card href={"/api/"} />',
      "[external](https://example.com/user-guide/)",
    ].join("\n");
    expect(rewriteDocsLinks(source, "v1.12")).toBe(
      [
        "See [setup](/v1.12/user-guide/setup/) and [API](/api/).",
        "![Login](/qdash/images/guides/login.gif)",
        "[ref]: /v1.12/developer-guide/architecture/",
        '<Card title="Use QDash" href="/v1.12/user-guide/">',
        "<LinkButton href='/v1.12/developer-guide/'>Dev</LinkButton>",
        '<Card href={"/v1.12/user-guide/setup/"} />',
        "<Card href={ '/v1.12/reference/' } />",
        '<Card href={"/api/"} />',
        "[external](https://example.com/user-guide/)",
      ].join("\n"),
    );
  });

  test("leaves frontmatter, fenced code, and inline code alone", () => {
    const source = [
      "---",
      "title: Page",
      "description: Links like [x](/user-guide/) stay in frontmatter",
      "---",
      "Use `[x](/user-guide/)` but follow [x](/user-guide/).",
      "Double ``code with ` and [x](/a/)`` then [y](/b/).",
      "````md",
      "[x](/user-guide/)",
      "```",
      "still code [x](/user-guide/)",
      "````",
      "~~~~",
      'href="/user-guide/"',
      "~~~~",
      "[after](/user-guide/)",
    ].join("\n");
    expect(rewriteDocsLinks(source, "v1.12")).toBe(
      [
        "---",
        "title: Page",
        "description: Links like [x](/user-guide/) stay in frontmatter",
        "---",
        "Use `[x](/user-guide/)` but follow [x](/v1.12/user-guide/).",
        "Double ``code with ` and [x](/a/)`` then [y](/v1.12/b/).",
        "````md",
        "[x](/user-guide/)",
        "```",
        "still code [x](/user-guide/)",
        "````",
        "~~~~",
        'href="/user-guide/"',
        "~~~~",
        "[after](/v1.12/user-guide/)",
      ].join("\n"),
    );
  });

  test("is idempotent", () => {
    const once = rewriteDocsLinks("[x](/user-guide/)", "v1.12");
    expect(rewriteDocsLinks(once, "v1.12")).toBe(once);
  });
});

test("the generated route serves the version's collection", () => {
  const route = versionRoute("v1.12");
  expect(route).toContain('getCollectionStaticPaths("docs-v1.12")');
  expect(route).toContain('getCollectionPage(Astro, "docs-v1.12")');
  expect(route).toContain('versionSidebar("v1.12")');
});

import { afterAll, beforeAll, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import { cpSync, existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import {
  parseMaxVersions,
  parseVersionOverride,
  rewriteDocsLinks,
  selectVersions,
  splitReleases,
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

describe("splitReleases", () => {
  test("serves the newest release at the root, whatever the order", () => {
    const [v9, v10, v12] = ["v1.9", "v1.10", "v1.12"].map((version) => ({ version, ref: `${version}.0` }));
    expect(splitReleases([v9, v12, v10])).toEqual({ current: v12, older: [v10, v9] });
    expect(splitReleases([v12])).toEqual({ current: v12, older: [] });
  });

  test("has no root release without a selection", () => {
    expect(splitReleases([])).toEqual({ current: null, older: [] });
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
      "/develop/user-guide/",
      "/demo/",
      "/demo/#/chip",
      "/llms.txt",
      "//example.com/x",
      "https://example.com/x",
      "#anchor",
      "./relative/",
    ]) {
      expect(versionUrl(url, "v1.12")).toBe(url);
      expect(versionUrl(url, "develop")).toBe(url);
    }
  });

  test("moves docs pages under develop", () => {
    expect(versionUrl("/user-guide/setup/#ports", "develop")).toBe("/develop/user-guide/setup/#ports");
    expect(versionUrl("/", "develop")).toBe("/develop/");
    // Only the whole segment is a version.
    expect(versionUrl("/developer-guide/", "develop")).toBe("/develop/developer-guide/");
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
    for (const version of ["v1.12", "develop"]) {
      const once = rewriteDocsLinks("[x](/user-guide/)", version);
      expect(once).toBe(`[x](/${version}/user-guide/)`);
      expect(rewriteDocsLinks(once, version)).toBe(once);
    }
  });
});

test("the generated route serves the version's collection", () => {
  const route = versionRoute("v1.12");
  expect(route).toContain('getCollectionStaticPaths("docs-v1.12")');
  expect(route).toContain('getCollectionPage(Astro, "docs-v1.12")');
  expect(route).toContain('versionSidebar("v1.12")');
  expect(route).not.toContain("editUrl");
  expect(route).not.toContain("getLastUpdated");
});

test("the develop route takes the edit link and date from the source page", () => {
  const route = versionRoute("develop");
  expect(route).toContain('getCollectionPage(Astro, "docs-develop")');
  expect(route).toContain('versionSidebar("develop")');
  expect(route).toContain('.replace("src/content/docs-develop/", "src/content/docs/")');
  expect(route).toContain("editUrl={editUrl}");
  expect(route).toContain("lastUpdated={lastUpdated}");
});

// The script end to end, on a repository with tagged docs.
describe("docs:prepare-versions", () => {
  let repo: string;
  let docs: string;

  const git = (...args: string[]) => {
    const result = spawnSync(
      "git",
      ["-c", "user.name=test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", ...args],
      { cwd: repo, encoding: "utf8", env: { ...process.env, GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_NOSYSTEM: "1" } },
    );
    if (result.status !== 0) throw new Error(result.stderr);
  };
  const read = (path: string) => readFileSync(join(docs, path), "utf8");
  const writePage = (text: string) => writeFileSync(join(docs, "src/content/docs/index.mdx"), text);
  const release = (tag: string) => {
    writePage(`${tag} [setup](/user-guide/setup/)\n`);
    git("add", ".");
    git("commit", "--quiet", "--no-verify", "-m", tag);
    git("tag", "--no-sign", tag);
  };
  const prepare = (env: Record<string, string> = {}, ...args: string[]) => {
    const { DOCS_MAX_VERSIONS: _max, DOCS_VERSION_TAGS: _tags, ...inherited } = process.env;
    const result = spawnSync(process.execPath, [join(docs, "scripts/prepare-versions.ts"), ...args], {
      cwd: docs,
      encoding: "utf8",
      env: { ...inherited, ...env },
    });
    expect(result.stderr).toBe("");
    expect(result.status).toBe(0);
  };
  const generated = () =>
    [
      ...readdirSync(join(docs, "src/content")).filter((name) => name !== "docs"),
      ...readdirSync(join(docs, "src/pages")).map((name) => `pages/${name}`),
      ...(existsSync(join(docs, ".generated-versions.json")) ? ["manifest"] : []),
    ].sort();

  beforeAll(() => {
    repo = mkdtempSync(join(tmpdir(), "qdash-prepare-versions-"));
    docs = join(repo, "docs");
    for (const folder of ["scripts", "src/content/docs", "src/pages"]) {
      mkdirSync(join(docs, folder), { recursive: true });
    }
    cpSync(join(import.meta.dir, "prepare-versions.ts"), join(docs, "scripts/prepare-versions.ts"));
    git("init", "--quiet");
    for (const tag of ["v1.10.0", "v1.11.0", "v1.11.1", "v1.12.4"]) release(tag);
    writePage("unreleased [setup](/user-guide/setup/) and [demo](/demo/)\n");
  });

  afterAll(() => rmSync(repo, { recursive: true, force: true }));

  test("serves the newest release at the root and the working tree under develop", () => {
    prepare();
    expect(generated()).toEqual([
      "docs-develop",
      "docs-latest",
      "docs-v1.10",
      "docs-v1.11",
      "manifest",
      "pages/develop",
      "pages/v1.10",
      "pages/v1.11",
    ]);
    expect(read("src/content/docs-latest/index.mdx")).toBe("v1.12.4 [setup](/user-guide/setup/)\n");
    expect(read("src/content/docs-develop/index.mdx")).toBe(
      "unreleased [setup](/develop/user-guide/setup/) and [demo](/demo/)\n",
    );
    expect(read("src/content/docs-v1.11/index.mdx")).toBe("v1.11.1 [setup](/v1.11/user-guide/setup/)\n");
    expect(read("src/content/docs/index.mdx")).toBe(
      "unreleased [setup](/user-guide/setup/) and [demo](/demo/)\n",
    );
    const commit = expect.stringMatching(/^[0-9a-f]{40}$/);
    expect(JSON.parse(read(".generated-versions.json"))).toEqual({
      current: { version: "v1.12", ref: "v1.12.4", commit },
      versions: [
        { version: "develop", ref: "HEAD", commit },
        { version: "v1.11", ref: "v1.11.1", commit },
        { version: "v1.10", ref: "v1.10.0", commit },
      ],
    });
  });

  test("DOCS_MAX_VERSIONS counts the root release, and DOCS_VERSION_TAGS replaces the tags", () => {
    prepare({ DOCS_MAX_VERSIONS: "1" });
    expect(generated()).toEqual(["docs-develop", "docs-latest", "manifest", "pages/develop"]);
    prepare({ DOCS_VERSION_TAGS: "v1.10=v1.10.0,v1.13=HEAD" });
    expect(JSON.parse(read(".generated-versions.json")).current.version).toBe("v1.13");
    expect(generated()).toContain("docs-v1.10");
  });

  test("generates nothing without a release, and --clean removes everything", () => {
    for (const env of [{ DOCS_MAX_VERSIONS: "0" }, { DOCS_VERSION_TAGS: "" }]) {
      prepare();
      prepare(env);
      expect(generated()).toEqual([]);
    }
    prepare();
    prepare({}, "--clean");
    expect(generated()).toEqual([]);
  });
});

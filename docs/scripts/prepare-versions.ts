// Generate the docs versions of the site from Git release tags.
//
// `latest`, served at the site root, is the newest stable release: its src/content/docs/ is
// extracted to src/content/docs-latest/ with its links unchanged. The working tree's
// src/content/docs/ becomes `develop`, copied to src/content/docs-develop/ and served under
// /develop/. Each older release is extracted to src/content/docs-<version>/ and served under
// /<version>/. The internal links of `develop` and the older releases move under their prefix, and
// each of them gets the route src/pages/<version>/[...slug].astro. The versions are recorded in
// .generated-versions.json, which src/lib/versions.ts reads. All of it is gitignored and is
// removed before every run, so the result depends only on the tags and the working tree. With no
// release selected, nothing is generated and the site serves the working tree at the root.
//
// Selection: the highest stable `vX.Y.Z` tag of each minor release, newest first, skipping tags
// whose tree has no Nimbus docs (releases before the Nimbus migration), capped at
// DOCS_MAX_VERSIONS (default 3), which counts `latest` but not `develop`.
//
// Environment:
//   DOCS_MAX_VERSIONS  How many releases to serve (default 3; 0 serves the working tree only).
//   DOCS_VERSION_TAGS  Explicit `<version>=<ref>` list instead of the tags, for example
//                      `v1.12=HEAD` or `v1.12=v1.12.0,v1.11=v1.11.0`. A bare `v1.12.3` stands
//                      for `v1.12=v1.12.3`. The newest version is `latest`. An empty value
//                      selects no releases.
//
// Usage (from docs/): bun run docs:prepare-versions [-- --clean]
//   --clean  Only remove the generated versions.

import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

const DOCS_ROOT = resolve(import.meta.dir, "..");
const CONTENT_DIR = join(DOCS_ROOT, "src", "content");
const PAGES_DIR = join(DOCS_ROOT, "src", "pages");
export const MANIFEST_PATH = join(DOCS_ROOT, ".generated-versions.json");
// Astro's content-layer store (the default `cacheDir`). It still lists the pages of removed
// versions, and Astro doesn't reset it, because src/content.config.ts doesn't change.
const ASTRO_CACHE = join(DOCS_ROOT, "node_modules", ".astro");
/** The docs pages, relative to the repository root. */
const DOCS_SOURCE = "docs/src/content/docs";
const DEFAULT_MAX_VERSIONS = 3;

/** A docs version label: `v<major>.<minor>`. */
export const VERSION_LABEL = /^v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)$/;
/** The label and URL segment of the unreleased docs. */
export const DEVELOP = "develop";
/** The content folder of the release served at the root is `docs-latest`. */
const LATEST = "latest";
const STABLE_TAG = /^v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;

export interface SelectedVersion {
  /** The label and URL segment, such as `v1.12`. */
  version: string;
  /** The Git ref the snapshot comes from, such as `v1.12.3`. */
  ref: string;
}

type Semver = [number, number, number];

function parseStableTag(tag: string): Semver | null {
  const match = STABLE_TAG.exec(tag);
  return match ? [Number(match[1]), Number(match[2]), Number(match[3])] : null;
}

function compareSemver(a: Semver, b: Semver): number {
  return a[0] - b[0] || a[1] - b[1] || a[2] - b[2];
}

/**
 * The highest stable patch tag of each minor release, newest first, keeping only tags that
 * `hasDocs`, capped at `max`. Prerelease and malformed tags are ignored.
 */
export function selectVersions(
  tags: string[],
  { max, hasDocs }: { max: number; hasDocs: (tag: string) => boolean },
): SelectedVersion[] {
  const latestPatch = new Map<string, { tag: string; semver: Semver }>();
  for (const tag of tags) {
    const semver = parseStableTag(tag);
    if (!semver) continue;
    const version = `v${semver[0]}.${semver[1]}`;
    const current = latestPatch.get(version);
    if (!current || compareSemver(semver, current.semver) > 0) {
      latestPatch.set(version, { tag, semver });
    }
  }
  const selected: SelectedVersion[] = [];
  const newestFirst = [...latestPatch.entries()].sort(([, a], [, b]) => compareSemver(b.semver, a.semver));
  for (const [version, { tag }] of newestFirst) {
    if (selected.length >= max) break;
    if (hasDocs(tag)) selected.push({ version, ref: tag });
  }
  return selected;
}

/** Split the selected releases into the newest, served at the root, and the older ones. */
export function splitReleases(selected: SelectedVersion[]): {
  current: SelectedVersion | null;
  older: SelectedVersion[];
} {
  const newestFirst = [...selected].sort((a, b) =>
    compareSemver(parseStableTag(`${b.version}.0`)!, parseStableTag(`${a.version}.0`)!),
  );
  return { current: newestFirst[0] ?? null, older: newestFirst.slice(1) };
}

/** Parse DOCS_VERSION_TAGS: comma-separated `<version>=<ref>` entries or bare `vX.Y.Z` tags. */
export function parseVersionOverride(value: string): SelectedVersion[] {
  const selected: SelectedVersion[] = [];
  for (const raw of value.split(",")) {
    const item = raw.trim();
    if (item === "") continue;
    let version: string;
    let ref: string;
    if (item.includes("=")) {
      const parts = item.split("=").map((part) => part.trim());
      if (parts.length !== 2) {
        throw new Error(`DOCS_VERSION_TAGS: "${item}" must have exactly one "=".`);
      }
      [version, ref] = parts;
    } else {
      const semver = parseStableTag(item);
      if (!semver) throw new Error(`DOCS_VERSION_TAGS: "${item}" is not <version>=<ref> or a vX.Y.Z tag.`);
      version = `v${semver[0]}.${semver[1]}`;
      ref = item;
    }
    if (!VERSION_LABEL.test(version)) {
      throw new Error(`DOCS_VERSION_TAGS: version "${version}" must look like v1.12.`);
    }
    if (ref === "") throw new Error(`DOCS_VERSION_TAGS: version "${version}" has no ref.`);
    if (selected.some((entry) => entry.version === version)) {
      throw new Error(`DOCS_VERSION_TAGS: version "${version}" is listed twice.`);
    }
    selected.push({ version, ref });
  }
  return selected;
}

export function parseMaxVersions(value: string | undefined): number {
  if (value === undefined || value.trim() === "") return DEFAULT_MAX_VERSIONS;
  const max = Number(value);
  if (!Number.isInteger(max) || max < 0) {
    throw new Error(`DOCS_MAX_VERSIONS must be a non-negative integer, got "${value}".`);
  }
  return max;
}

// Top-level folders that are not versioned: the API reference, the live demo, and files under the
// base.
const UNVERSIONED = new Set(["api", "demo", "qdash"]);

/** Whether a folder or URL segment names a generated version. */
function isVersionSegment(segment: string): boolean {
  return segment === DEVELOP || VERSION_LABEL.test(segment);
}

/** Move one site-relative docs URL under `/<version>/`, or return it unchanged. */
export function versionUrl(url: string, version: string): string {
  if (!url.startsWith("/") || url.startsWith("//")) return url;
  const pathEnd = url.search(/[?#]/);
  const path = pathEnd === -1 ? url : url.slice(0, pathEnd);
  const segments = path.split("/").filter(Boolean);
  const top = segments[0] ?? "";
  if (UNVERSIONED.has(top) || isVersionSegment(top)) return url;
  // A file such as an image or a download, not a page.
  if (/\.[a-z0-9]+$/i.test(segments.at(-1) ?? "")) return url;
  return `/${version}${url}`;
}

/** Rewrite the links of one line of Markdown or MDX text that is not code. */
function rewriteProse(text: string, version: string): string {
  const move = (url: string): string => versionUrl(url, version);
  return (
    text
      // Inline links and images: [text](/path) and [text](</path>).
      .replace(/(\]\(\s*<?)(\/[^\s)>]*)/g, (_, lead: string, url: string) => lead + move(url))
      // Reference definitions: [label]: /path
      .replace(/^(\s{0,3}\[[^\]]+\]:\s*<?)(\/\S*?)(>?(?:\s|$))/, (_, lead: string, url: string, tail: string) =>
        lead + move(url) + tail,
      )
      // JSX and HTML links: href="/path", href='/path', href={"/path"}, and href={'/path'}.
      .replace(/(\bhref=\{?\s*)(["'])(\/[^"']*)\2/g, (_, attr: string, quote: string, url: string) =>
        attr + quote + move(url) + quote,
      )
  );
}

/** Apply `rewrite` to the parts of a line outside inline code spans. */
function outsideInlineCode(line: string, rewrite: (text: string) => string): string {
  let result = "";
  let index = 0;
  while (index < line.length) {
    const open = line.indexOf("`", index);
    if (open === -1) break;
    const ticks = /^`+/.exec(line.slice(open))![0];
    const close = line.indexOf(ticks, open + ticks.length);
    if (close === -1) break;
    result += rewrite(line.slice(index, open)) + line.slice(open, close + ticks.length);
    index = close + ticks.length;
  }
  return result + rewrite(line.slice(index));
}

/**
 * Move every internal docs link of a Markdown or MDX page under `/<version>/`, so a snapshot
 * page links within its version. Fenced code, inline code, frontmatter, external URLs, the API
 * reference, the live demo, files under `/qdash/`, files with an extension, and links that already carry a
 * version stay as they are.
 */
export function rewriteDocsLinks(source: string, version: string): string {
  const lines = source.split("\n");
  let fence: { char: string; length: number } | null = null;
  let frontmatter = lines[0]?.trim() === "---";
  return lines
    .map((line, index) => {
      if (frontmatter) {
        if (index > 0 && line.trim() === "---") frontmatter = false;
        return line;
      }
      const marker = /^\s*(`{3,}|~{3,})(.*)$/.exec(line);
      if (fence) {
        if (marker && marker[1][0] === fence.char && marker[1].length >= fence.length && marker[2].trim() === "") {
          fence = null;
        }
        return line;
      }
      if (marker) {
        fence = { char: marker[1][0], length: marker[1].length };
        return line;
      }
      return outsideInlineCode(line, (text) => rewriteProse(text, version));
    })
    .join("\n");
}

/** The route that serves a version's collection under `/<version>/`. */
export function versionRoute(version: string): string {
  const develop = version === DEVELOP;
  // `develop` is a copy of src/content/docs/, so its pages keep the edit link and Git date of
  // their source. A release snapshot is not edited and its files are not in the repository.
  const sourceImports = develop ? "\n  getEditUrl,\n  getLastUpdated," : "";
  const sourceData = develop
    ? `const source = {
  ...entry,
  filePath: entry.filePath?.replace("src/content/docs-${DEVELOP}/", "src/content/docs/"),
};
const editUrl = await getEditUrl(source);
const lastUpdated = entry.data.lastUpdated ?? (await getLastUpdated(source));
`
    : "";
  const sourceProps = develop
    ? "lastUpdated={lastUpdated}\n  editUrl={editUrl}"
    : "lastUpdated={entry.data.lastUpdated}";
  return `---
// Generated by scripts/prepare-versions.ts; do not edit. Serves the generated
// docs-${version} collection under /${version}/.
import DocsLayout from "../../layouts/DocsLayout.astro";
import {
  getCollectionStaticPaths,
  getCollectionPage,
  getSidebar,
  getPrevNext,
  getBreadcrumbs,
  getRouteFlags,
  getTOC,
  stripBase,${sourceImports}
} from "@cloudflare/nimbus-docs";
import { components } from "../../components";
import { versionSidebar } from "../../lib/version-sidebar";

export const getStaticPaths = getCollectionStaticPaths("docs-${version}");

const page = await getCollectionPage(Astro, "docs-${version}");
if (page instanceof Response) return page;
const { entry, Content, headings, markdownUrl, ogImageUrl } = page;

const currentSlug = stripBase(Astro.url.pathname, import.meta.env.BASE_URL).replace(/\\/$/, "") || "/";
const { tableOfContents: tocOn } = await getRouteFlags(entry);
const sidebar = await getSidebar(currentSlug, {
  collection: entry.collection,
  transform: await versionSidebar("${version}"),
});
const prevNext = await getPrevNext(currentSlug, {
  sidebarTree: sidebar,
  overrides: { prev: entry.data.prev, next: entry.data.next },
});
const breadcrumbs = await getBreadcrumbs(currentSlug, { collection: entry.collection });
const tocConfig = entry.data.tableOfContents;
const toc = tocOn && tocConfig !== false ? getTOC(headings, tocConfig) : false;
const socialImage = entry.data.socialImage ?? ogImageUrl;
${sourceData}---

<DocsLayout
  title={entry.data.title}
  description={entry.data.description}
  sidebar={sidebar}
  headings={toc}
  breadcrumbs={breadcrumbs}
  prevNext={prevNext}
  mode={entry.data.mode}
  banner={entry.data.banner}
  head={entry.data.head}
  searchable={entry.data.searchable}
  noindex={entry.data.noindex}
  markdownUrl={markdownUrl}
  socialImage={socialImage}
  ${sourceProps}
  draft={entry.data.draft}
  audience={entry.data.audience}
  collection={entry.collection}
  entryId={entry.id}
>
  <Content components={components} />
</DocsLayout>
`;
}

function git(args: string[], cwd: string): string {
  const result = spawnSync("git", args, { cwd, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 });
  if (result.error) throw result.error;
  if (result.status !== 0) throw new Error(`git ${args.join(" ")} failed: ${result.stderr.trim()}`);
  return result.stdout;
}

function hasDocsAt(ref: string, repoRoot: string): boolean {
  const result = spawnSync("git", ["cat-file", "-e", `${ref}^{commit}:${DOCS_SOURCE}`], { cwd: repoRoot });
  return result.status === 0;
}

/** Remove every generated version folder, route, and the manifest. */
export function cleanGenerated(): string[] {
  const removed: string[] = [];
  for (const entry of readdirSync(CONTENT_DIR, { withFileTypes: true })) {
    if (!entry.isDirectory() || !entry.name.startsWith("docs-")) continue;
    const version = entry.name.slice("docs-".length);
    if (version !== LATEST && !isVersionSegment(version)) continue;
    rmSync(join(CONTENT_DIR, entry.name), { recursive: true, force: true });
    removed.push(version);
  }
  for (const entry of readdirSync(PAGES_DIR, { withFileTypes: true })) {
    if (entry.isDirectory() && isVersionSegment(entry.name)) {
      rmSync(join(PAGES_DIR, entry.name), { recursive: true, force: true });
    }
  }
  rmSync(MANIFEST_PATH, { force: true });
  return removed;
}

function* markdownFiles(dir: string): Generator<string> {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* markdownFiles(path);
    else if (/\.mdx?$/.test(entry.name)) yield path;
  }
}

/** Extract the docs pages at `ref` into `target`. */
function extractDocs(ref: string, target: string, repoRoot: string): void {
  const staging = mkdtempSync(join(tmpdir(), "qdash-docs-version-"));
  try {
    const archive = spawnSync("git", ["archive", "--format=tar", `${ref}^{commit}`, DOCS_SOURCE], {
      cwd: repoRoot,
      maxBuffer: 512 * 1024 * 1024,
    });
    if (archive.status !== 0) {
      throw new Error(`git archive ${ref} failed: ${archive.stderr.toString().trim()}`);
    }
    const untar = spawnSync("tar", ["-x", "-f", "-", "-C", staging], { input: archive.stdout });
    if (untar.status !== 0) throw new Error(`tar failed for ${ref}: ${untar.stderr.toString().trim()}`);

    renameSync(join(staging, DOCS_SOURCE), target);
  } finally {
    rmSync(staging, { recursive: true, force: true });
  }
}

/** Move the links of a version's pages under `/<version>/` and add its route. */
function mountVersion(version: string): void {
  for (const file of markdownFiles(join(CONTENT_DIR, `docs-${version}`))) {
    writeFileSync(file, rewriteDocsLinks(readFileSync(file, "utf8"), version));
  }
  mkdirSync(join(PAGES_DIR, version), { recursive: true });
  writeFileSync(join(PAGES_DIR, version, "[...slug].astro"), versionRoute(version));
}

function readManifest(): string {
  try {
    return readFileSync(MANIFEST_PATH, "utf8");
  } catch {
    return "";
  }
}

/** Drop Astro's content cache when the versions changed, or the build imports removed pages. */
function resetAstroCacheIfChanged(previous: string): void {
  if (readManifest() === previous) return;
  rmSync(ASTRO_CACHE, { recursive: true, force: true });
  console.log("Versions changed; removed the Astro content cache (node_modules/.astro/).");
}

function main(argv: string[]): number {
  const previous = readManifest();
  const removed = cleanGenerated();
  if (removed.length > 0) console.log(`Removed generated versions: ${removed.join(", ")}`);
  if (argv.includes("--clean")) {
    resetAstroCacheIfChanged(previous);
    return 0;
  }

  const repoRoot = git(["rev-parse", "--show-toplevel"], DOCS_ROOT).trim();
  const override = process.env.DOCS_VERSION_TAGS;
  let selected: SelectedVersion[];
  if (override !== undefined) {
    selected = parseVersionOverride(override);
    for (const { version, ref } of selected) {
      if (!hasDocsAt(ref, repoRoot)) throw new Error(`${version}=${ref}: ${ref} has no ${DOCS_SOURCE}.`);
    }
  } else {
    const tags = git(["tag", "--list", "v*"], repoRoot).split("\n").filter(Boolean);
    selected = selectVersions(tags, {
      max: parseMaxVersions(process.env.DOCS_MAX_VERSIONS),
      hasDocs: (tag) => hasDocsAt(tag, repoRoot),
    });
  }

  const { current, older } = splitReleases(selected);
  if (!current) {
    resetAstroCacheIfChanged(previous);
    console.log("No release selected; the site serves the working tree at the root.");
    return 0;
  }

  const record = (entry: SelectedVersion, folder: string) => {
    const commit = git(["rev-parse", `${entry.ref}^{commit}`], repoRoot).trim();
    const pages = [...markdownFiles(join(CONTENT_DIR, folder))].length;
    console.log(`${entry.version}: ${pages} pages from ${entry.ref} (${commit.slice(0, 12)})`);
    return { ...entry, commit };
  };

  extractDocs(current.ref, join(CONTENT_DIR, `docs-${LATEST}`), repoRoot);
  cpSync(join(CONTENT_DIR, "docs"), join(CONTENT_DIR, `docs-${DEVELOP}`), { recursive: true });
  mountVersion(DEVELOP);
  for (const { version, ref } of older) {
    extractDocs(ref, join(CONTENT_DIR, `docs-${version}`), repoRoot);
    mountVersion(version);
  }

  const manifest = {
    current: record(current, `docs-${LATEST}`),
    versions: [{ version: DEVELOP, ref: "HEAD" }, ...older].map((entry) =>
      record(entry, `docs-${entry.version}`),
    ),
  };
  writeFileSync(MANIFEST_PATH, `${JSON.stringify(manifest, null, 2)}\n`);
  resetAstroCacheIfChanged(previous);
  return 0;
}

if (import.meta.main) {
  try {
    process.exitCode = main(process.argv.slice(2));
  } catch (cause) {
    console.error(cause instanceof Error ? cause.message : String(cause));
    process.exitCode = 1;
  }
}

/**
 * Adjusts what assumes that the site root serves src/content/docs/ to a root that serves the
 * newest release, whose pages can differ from those of develop.
 */
import type { VersionAlternatesTable, VersionPageRef } from "@cloudflare/nimbus-docs/types";

const pageOf = (path: string): string => path.replace(/[?#].*$/, "").replace(/^\/+|\/+$/g, "");

/**
 * Where a site-relative page path is served: unchanged when the release at the root has the page,
 * else under `/develop/`. `latest` is null when the root serves src/content/docs/.
 */
export function rootPath(path: string, latest: Set<string> | null): string {
  if (!latest || !path.startsWith("/")) return path;
  const page = pageOf(path);
  if (page === "api" || page.startsWith("api/") || latest.has(page)) return path;
  return `/develop${path}`;
}

/**
 * The redirects of moved pages for the root. A page that moved after the release still has its old
 * path there, so that path gets no redirect; other targets the release lacks lead to `develop`.
 */
export function rootRedirects(
  redirects: Record<string, string>,
  latest: Set<string> | null,
): Record<string, string> {
  if (!latest) return redirects;
  return Object.fromEntries(
    Object.entries(redirects)
      .filter(([from]) => !latest.has(pageOf(from)))
      .map(([from, to]) => [from, rootPath(to, latest)]),
  );
}

/**
 * Redirects from the folder a release had under its own version to its pages at the root. The site
 * served a release under `/<version>/` before `latest` moved to the root, and a link that pins the
 * newest version keeps working. Keys are page folders without slashes at the ends.
 */
export function versionFolderRedirects(version: string, latest: Set<string> | null): Record<string, string> {
  if (!latest) return {};
  return Object.fromEntries(
    [...latest].map((page) => (page ? [`${version}/${page}`, `/${page}/`] : [version, "/"])),
  );
}

/** One docs version: its Nimbus collection, URL prefix, and pages. The first one is the root. */
export interface VersionPages {
  version: string;
  collection: string;
  pages: Set<string>;
}

/** Links each page to the same path in the other versions, and to the root's as its canonical. */
export function versionAlternates(versions: VersionPages[]): VersionAlternatesTable {
  const byPage = new Map<string, VersionPageRef[]>();
  versions.forEach(({ version, collection, pages }, index) => {
    const prefix = index === 0 ? "/" : `/${version}/`;
    for (const page of pages) {
      // Astro gives the index page of the collection the ID `index`.
      const ref = { collection, version, slug: page || "index", url: page ? `${prefix}${page}/` : prefix };
      byPage.set(page, [...(byPage.get(page) ?? []), ref]);
    }
  });
  const table: VersionAlternatesTable = {};
  for (const refs of byPage.values()) {
    const current = refs.find((ref) => ref.version === versions[0].version) ?? null;
    for (const self of refs) {
      table[`${self.collection}:${self.slug}`] = {
        self,
        alternates: refs.filter((ref) => ref !== self),
        canonical: current === self ? null : current,
      };
    }
  }
  return table;
}

/**
 * The sidebar in `astro.config.ts` lists the pages of develop. Each docs version
 * reuses it without the links whose page the version doesn't have, and with
 * every other docs link in that version, so its rail never leaves the version.
 */
import { getCollection } from "astro:content";
import type { SidebarItem, SidebarTransform } from "@cloudflare/nimbus-docs/types";

const trim = (path: string): string => path.replace(/^\/+|\/+$/g, "");

/** Keep the links to pages of `collection`, moved under `prefix` (`""` for the site root). */
async function sidebarFor(collection: string, prefix: string): Promise<SidebarTransform> {
  const entries = await getCollection(collection as "docs");
  const pages = new Set(entries.map((entry) => trim(`${prefix}/${entry.id.replace(/(^|\/)index$/, "")}`)));

  const move = (items: SidebarItem[], currentSlug: string): SidebarItem[] =>
    items.flatMap((item): SidebarItem[] => {
      if (item.type === "group") {
        const children = move(item.children, currentSlug);
        return children.length > 0 ? [{ ...item, children }] : [];
      }
      // External links and the API reference, which has no versions, stay.
      if (item.type !== "link" || trim(item.href).split("/")[0] === "api") return [item];
      const [path, hash = ""] = item.href.split("#");
      const page = trim(`${prefix}/${trim(path)}`);
      if (!pages.has(page)) return [];
      if (prefix === "") return [item];
      const href = `/${page}/${hash ? `#${hash}` : ""}`;
      return [{ ...item, href, isCurrent: page === trim(currentSlug) }];
    });

  return ({ tree, currentSlug }) => move(tree, currentSlug);
}

/** The sidebar of a version served under `/<version>/`. */
export function versionSidebar(version: string): Promise<SidebarTransform> {
  return sidebarFor(`docs-${version}`, version);
}

/** The sidebar of the release at the site root. */
export function currentSidebar(): Promise<SidebarTransform> {
  return sidebarFor("docs", "");
}

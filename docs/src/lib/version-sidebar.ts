/**
 * The sidebar in `astro.config.ts` lists `latest` pages. A frozen version
 * reuses it with every docs link moved under `/<version>/`, and drops a link
 * whose page the version doesn't have, so its rail never leaves the version.
 */
import { getCollection } from "astro:content";
import type { SidebarItem, SidebarTransform } from "@cloudflare/nimbus-docs/types";

const trim = (path: string): string => path.replace(/^\/+|\/+$/g, "");

export async function versionSidebar(version: string): Promise<SidebarTransform> {
  const entries = await getCollection(`docs-${version}` as "docs");
  const pages = new Set(entries.map((entry) => trim(`${version}/${entry.id.replace(/(^|\/)index$/, "")}`)));

  const move = (items: SidebarItem[], currentSlug: string): SidebarItem[] =>
    items.flatMap((item): SidebarItem[] => {
      if (item.type === "group") {
        const children = move(item.children, currentSlug);
        return children.length > 0 ? [{ ...item, children }] : [];
      }
      // External links and the API reference, which has no versions, stay.
      if (item.type !== "link" || trim(item.href).split("/")[0] === "api") return [item];
      const [path, hash = ""] = item.href.split("#");
      const page = trim(`${version}/${trim(path)}`);
      if (!pages.has(page)) return [];
      const href = `/${page}/${hash ? `#${hash}` : ""}`;
      return [{ ...item, href, isCurrent: page === trim(currentSlug) }];
    });

  return ({ tree, currentSlug }) => move(tree, currentSlug);
}

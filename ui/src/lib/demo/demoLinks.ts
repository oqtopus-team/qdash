import { appUrl } from "@/lib/navigation";

/**
 * Points plain `<a href="/chip/…">` links at the demo's hash routes.
 *
 * Router links already carry the hash form. The others name a path from the root of the site,
 * which the demo, hosted in a subdirectory, does not own. They are rewritten just before the
 * browser reads them, so new tabs and "Copy link" work as well as clicks. Returns a function that
 * stops the rewriting.
 */
export function rewriteDemoLinks(root: Document = document): () => void {
  const rewrite = (event: Event) => {
    if (!(event.target instanceof Element)) return;
    const link = event.target.closest('a[href^="/"]');
    const href = link?.getAttribute("href");
    // A router link starts with the page's own path; `//host` is another site.
    if (!link || !href || href.startsWith("//") || href.includes("#/")) return;
    link.setAttribute("href", appUrl(href));
  };
  const events = ["pointerdown", "focusin", "click"] as const;
  for (const name of events) root.addEventListener(name, rewrite, { capture: true });
  return () => {
    for (const name of events) root.removeEventListener(name, rewrite, { capture: true });
  };
}

/**
 * Old page paths as static redirect pages.
 *
 * Astro writes `redirects` targets as given, without the base, so this adds
 * the base Astro resolved for the build: `/qdash` by default, or a `--base`
 * override. It registers the redirects for Astro, which writes
 * `<path>/index.html`, and adds the base to the redirects Nimbus registers
 * for pages an older version lacks.
 *
 * The VitePress site served every page as `<path>.html`, so links to the old
 * site carry that suffix. GitHub Pages serves files as they are, so after the
 * build this also writes a redirect page at `<path>.html` for every built
 * docs page and every entry in `redirects`. New folders (`exclude`), such as
 * the API reference and older docs versions, get none. A page that already exists at that path
 * is left alone.
 */
import { existsSync, mkdirSync, readdirSync, writeFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";
import type { AstroIntegration } from "astro";

interface Options {
  /** Old site-relative path, without the base → new path or absolute URL. */
  redirects: Record<string, string>;
  /**
   * Page folder, without the base or slashes at the ends → new path. The build writes a redirect
   * page only at `<folder>/index.html`, and Nimbus doesn't see it as a route of the site.
   */
  folders?: Record<string, string>;
  /** Where a redirect target that Nimbus registered is served, such as under a docs version. */
  resolve?: (path: string) => string;
  /** Top-level folders the VitePress site never served, such as the API reference. */
  exclude?: string[];
}

const escapeAttr = (value: string): string =>
  value.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");

/** A redirect page that keeps the reader's `#fragment` unless the target has its own. */
export function redirectPage(target: string): string {
  const attr = escapeAttr(target);
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Redirecting to ${attr}</title>
<meta name="robots" content="noindex">
<link rel="canonical" href="${attr}">
<meta http-equiv="refresh" content="0;url=${attr}">
<script>(function(t){location.replace(t.indexOf("#")<0?t+location.hash:t)})(${JSON.stringify(target).replace(/</g, "\\u003c")})</script>
</head>
<body><a href="${attr}">${attr}</a></body>
</html>
`;
}

function* builtPages(dir: string): Generator<string> {
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) yield* builtPages(path);
    else if (entry.name === "index.html") yield path;
  }
}

export function legacyRedirects({ redirects, folders = {}, resolve = (path) => path, exclude = [] }: Options): AstroIntegration {
  // Set from the resolved config, which includes a `--base` override.
  let prefix = "";
  const withBase = (path: string): string => (path.startsWith("/") ? `${prefix}${path}` : path);

  return {
    name: "qdash:legacy-redirects",
    hooks: {
      "astro:config:setup": ({ config, updateConfig }) => {
        prefix = config.base.replace(/\/$/, "");
        // Nimbus registers its redirects for pages an older version lacks
        // before this hook runs, also without the base.
        const injected = Object.entries(config.redirects).flatMap(([from, to]) =>
          typeof to === "string" && to.startsWith("/") && !to.startsWith(`${prefix}/`)
            ? [[from, withBase(resolve(to))]]
            : [],
        );
        updateConfig({
          redirects: Object.fromEntries([
            ...injected,
            ...Object.entries(redirects).map(([from, to]) => [from, withBase(to)]),
          ]),
        });
      },
      "astro:build:done": ({ dir, logger }) => {
        const outDir = fileURLToPath(dir);
        const targets = new Map<string, string>();

        for (const file of builtPages(outDir)) {
          const page = relative(outDir, file).split(sep).slice(0, -1).join("/");
          const top = page.split("/")[0];
          if (page === "" || exclude.includes(top)) continue;
          targets.set(page, withBase(`/${page}/`));
        }
        // An old path goes straight to its final target, not through the
        // redirect page Astro wrote for its clean form.
        for (const [from, to] of Object.entries(redirects)) {
          targets.set(from.replace(/^\/|\/$/g, ""), withBase(to));
        }

        let written = 0;
        for (const [page, target] of targets) {
          const file = join(outDir, `${page}.html`);
          if (existsSync(file)) continue;
          writeFileSync(file, redirectPage(target));
          written += 1;
        }
        logger.info(`wrote ${written} .html redirect pages`);

        for (const [folder, target] of Object.entries(folders)) {
          const file = join(outDir, folder, "index.html");
          if (existsSync(file)) continue;
          mkdirSync(join(outDir, folder), { recursive: true });
          writeFileSync(file, redirectPage(withBase(target)));
        }
      },
    },
  };
}

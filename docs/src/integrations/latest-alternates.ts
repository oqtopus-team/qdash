/**
 * Links the versions of a page by the pages the site root really serves.
 *
 * Nimbus builds its table of a page's other versions (the version picker, the version banner, and
 * the canonical and alternate links) from src/content/docs/, whatever folder the `docs` collection
 * reads. When the root serves the newest release from src/content/docs-latest/, that table links
 * unreleased pages to root URLs that don't exist, so this replaces it in Nimbus's virtual module.
 * It matches pages by path only: the `previousSlug` frontmatter field has no effect.
 */
import type { AstroIntegration } from "astro";
import { versionAlternates } from "../lib/latest-snapshot";
import { contentPages, docsCurrentVersion, docsVersions, hasPreparedLatest } from "../lib/versions";

const NIMBUS_CONFIG = "\0virtual:nimbus/config";
const TABLE = /^export const versionAlternates = .*;$/m;

export function latestAlternates(): AstroIntegration {
  return {
    name: "qdash:latest-alternates",
    hooks: {
      "astro:config:setup": ({ updateConfig }) => {
        if (!hasPreparedLatest()) return;
        const table = versionAlternates([
          { version: docsCurrentVersion(), collection: "docs", pages: contentPages("docs-latest") },
          ...docsVersions().map((version) => ({
            version,
            collection: `docs-${version}`,
            pages: contentPages(`docs-${version}`),
          })),
        ]);
        const replacement = `export const versionAlternates = ${JSON.stringify(table)};`;
        updateConfig({
          vite: {
            plugins: [
              {
                name: "qdash:latest-alternates",
                transform(code, id) {
                  if (id !== NIMBUS_CONFIG) return undefined;
                  if (!TABLE.test(code)) {
                    throw new Error("Nimbus no longer exports versionAlternates; update latest-alternates.ts.");
                  }
                  return { code: code.replace(TABLE, () => replacement), map: null };
                },
              },
            ],
          },
        });
      },
    },
  };
}

/**
 * Serves the published Agent Skills under the site's base.
 *
 * Nimbus writes the skills index at dist/.well-known/agent-skills/index.json
 * with artifact URLs from the origin root (`/.well-known/...`), expecting the
 * folder to be deployed there. A GitHub Pages project site does not own its
 * origin root, so the folder is served under the base instead
 * (`/qdash/.well-known/...`). After Nimbus's build step, this adds the base to
 * the artifact URLs; the digests cover the artifacts, not the index, so they
 * stay valid.
 */
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import type { AstroIntegration } from "astro";

interface SkillsIndex {
  skills: { url: string }[];
}

export function skillsBase(): AstroIntegration {
  let prefix = "";

  return {
    name: "qdash:skills-base",
    hooks: {
      "astro:config:setup": ({ config }) => {
        prefix = config.base.replace(/\/$/, "");
      },
      "astro:build:done": ({ dir, logger }) => {
        const file = join(fileURLToPath(dir), ".well-known", "agent-skills", "index.json");
        if (!prefix || !existsSync(file)) return;
        const index = JSON.parse(readFileSync(file, "utf8")) as SkillsIndex;
        for (const skill of index.skills) {
          if (skill.url.startsWith("/.well-known/")) skill.url = `${prefix}${skill.url}`;
        }
        writeFileSync(file, `${JSON.stringify(index, null, 2)}\n`);
        logger.info(`served ${index.skills.length} Agent Skills under ${prefix}/.well-known/`);
      },
    },
  };
}

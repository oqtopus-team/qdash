/**
 * A Bun macro: `import ... with { type: "macro" }` runs this function while bundling and
 * inlines what it returns, so the standalone executable carries the skills and versions of the
 * bundled pi packages (binary.ts).
 */
import { readFileSync } from "node:fs";
import { join, relative, sep } from "node:path";
import { fileURLToPath } from "node:url";

import { loadSkillsFromDir } from "@earendil-works/pi-coding-agent";

import { bundledExtensions, extensionPackage, type EmbeddedPackage } from "./bundled-extensions.ts";

/** The bundled packages of this checkout, without their extension code. */
export function embeddedPackages(): Omit<EmbeddedPackage, "factory">[] {
  const packagesDir = fileURLToPath(new URL("../../../packages/", import.meta.url));
  return bundledExtensions(packagesDir).map(({ name, path }) => {
    const { skills, diagnostics } = loadSkillsFromDir({ dir: join(path, "skills"), source: name });
    if (diagnostics.length > 0) {
      throw new Error(`skills of ${name}: ${diagnostics.map(({ message }) => message).join("; ")}`);
    }
    return {
      name,
      version: extensionPackage(join(path, "package.json"), [path])?.version ?? "unknown",
      skills: skills.map((skill) => ({
        name: skill.name,
        description: skill.description,
        disableModelInvocation: skill.disableModelInvocation,
        path: relative(path, skill.filePath).split(sep).join("/"),
        text: readFileSync(skill.filePath, "utf8"),
      })),
    };
  });
}

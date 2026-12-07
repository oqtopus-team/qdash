/**
 * The frozen docs versions that `scripts/prepare-versions.ts` generated from release tags,
 * newest first. Without its manifest, as after a fresh checkout, the site serves `latest` only.
 */
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const MANIFEST = fileURLToPath(new URL("../../.generated-versions.json", import.meta.url));

interface Manifest {
  versions: { version: string; ref: string; commit: string }[];
}

export function docsVersions(): string[] {
  if (!existsSync(MANIFEST)) return [];
  const manifest = JSON.parse(readFileSync(MANIFEST, "utf8")) as Manifest;
  return manifest.versions.map((entry) => entry.version);
}

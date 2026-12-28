/**
 * The docs versions that `scripts/prepare-versions.ts` generated: the newest release, served at
 * the root, then `develop` and the older releases, served under `/<version>/`. Without its
 * manifest, as after a fresh checkout, the site serves only src/content/docs/, at the root.
 *
 * The files are found relative to this module, so only the Astro configuration, the content
 * configuration, and scripts may use it; a bundled page has another location.
 */
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const MANIFEST = fileURLToPath(new URL("../../.generated-versions.json", import.meta.url));
const CONTENT_DIR = fileURLToPath(new URL("../content/", import.meta.url));

interface VersionEntry {
  version: string;
  ref: string;
  commit: string;
}

interface Manifest {
  current: VersionEntry;
  versions: VersionEntry[];
}

function readManifest(): Manifest | null {
  if (!existsSync(MANIFEST)) return null;
  const manifest = JSON.parse(readFileSync(MANIFEST, "utf8")) as Partial<Manifest>;
  // A manifest without `current` is from an older prepare-versions run.
  return manifest.current ? (manifest as Manifest) : null;
}

/** The label of the version at the root. */
export function docsCurrentVersion(): string {
  return readManifest()?.current.version ?? "develop";
}

/** The versions served under `/<version>/`: `develop`, then older releases, newest first. */
export function docsVersions(): string[] {
  return readManifest()?.versions.map((entry) => entry.version) ?? [];
}

/** Whether the root serves a release (src/content/docs-latest/) instead of src/content/docs/. */
export function hasPreparedLatest(): boolean {
  return readManifest() !== null;
}

/** The page paths of a content folder without slashes at the ends; its index page is `""`. */
export function contentPages(folder: string): Set<string> {
  return new Set(
    readdirSync(`${CONTENT_DIR}${folder}`, { recursive: true, encoding: "utf8" })
      .filter((file) => /\.mdx?$/.test(file))
      .map((file) =>
        file
          .replaceAll("\\", "/")
          .replace(/\.mdx?$/, "")
          .replace(/(^|\/)index$/, ""),
      ),
  );
}

/** The pages of the release at the root, or null when the root serves src/content/docs/. */
export function latestPages(): Set<string> | null {
  return hasPreparedLatest() ? contentPages("docs-latest") : null;
}

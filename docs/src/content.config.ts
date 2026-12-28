import { defineCollection } from "astro:content";
// `z` re-exported from `astro:content` is deprecated; import it from
// `astro/zod` (the pattern nimbus-docs' own schema helpers document).
import { z } from "astro/zod";
import {
  apiCollection,
  docsCollection,
} from "@cloudflare/nimbus-docs/content";
import { docsVersions, hasPreparedLatest } from "./lib/versions";

// Nimbus docs are agent-friendly by default. Set `audience: human` to flag a
// page that's written primarily for human readers. Every docs version shares
// these fields, so a released page validates the same way it did on develop.
const schemaFields = {
  audience: z.literal("human").optional(),
};

// The pages at the site root: the newest release that scripts/prepare-versions.ts
// extracted, or src/content/docs/ when no versions are prepared.
// The folder stays a computed option: `nimbus-docs lint` then names a page's
// collection by its folder, which the `collections` rules in astro.config.ts need.
const latestFolder = hasPreparedLatest() ? { base: "docs-latest" } : {};
const latest = defineCollection(docsCollection({ ...latestFolder, schemaFields }));
const api = defineCollection(apiCollection());

// `develop` and the older releases, served under /<version>/. They use the
// schema of `latest`.
// The type lists `docs-develop` even when no versions are prepared: its route
// exists only when they are.
type VersionCollections = Record<"docs-develop" | `docs-v${number}.${number}`, typeof latest>;
const versionCollections = Object.fromEntries(
  docsVersions().map((version) => [
    `docs-${version}`,
    defineCollection(docsCollection({ base: `docs-${version}`, schemaFields })),
  ]),
) as VersionCollections;

// The annotation types every `docs-<version>` entry as docs; a spread alone drops
// the dynamic keys from the type.
export const collections: { docs: typeof latest; api: typeof api } & VersionCollections = {
  docs: latest,
  ...versionCollections,
  // The API reference, generated from the `api` entry in astro.config.ts.
  api,
};

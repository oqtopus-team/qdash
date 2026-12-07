import { defineCollection } from "astro:content";
// `z` re-exported from `astro:content` is deprecated; import it from
// `astro/zod` (the pattern nimbus-docs' own schema helpers document).
import { z } from "astro/zod";
import {
  apiCollection,
  docsCollection,
} from "@cloudflare/nimbus-docs/content";
import { docsVersions } from "./lib/versions";

// Nimbus docs are agent-friendly by default. Set `audience: human` to flag a
// page that's written primarily for human readers. Every docs version shares
// these fields, so a frozen page validates the same way it did when current.
const schemaFields = {
  audience: z.literal("human").optional(),
};

const latest = defineCollection(docsCollection({ schemaFields }));
const api = defineCollection(apiCollection());

// Frozen snapshots generated from release tags (scripts/prepare-versions.ts),
// served under /<version>/. They use the schema of `latest`.
const versionCollections = Object.fromEntries(
  docsVersions().map((version) => [
    `docs-${version}`,
    defineCollection(docsCollection({ base: `docs-${version}`, schemaFields })),
  ]),
);

// The annotation types every `docs-vX.Y` entry as docs; a spread alone drops
// the dynamic keys from the type.
export const collections: { docs: typeof latest; api: typeof api } & Record<
  `docs-v${number}.${number}`,
  typeof latest
> = {
  // `latest`, built from develop.
  docs: latest,
  ...versionCollections,
  // The API reference, generated from the `api` entry in astro.config.ts.
  api,
};

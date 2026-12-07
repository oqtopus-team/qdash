import { defineCollection } from "astro:content";
// `z` re-exported from `astro:content` is deprecated; import it from
// `astro/zod` (the pattern nimbus-docs' own schema helpers document).
import { z } from "astro/zod";
import {
  apiCollection,
  docsCollection,
} from "@cloudflare/nimbus-docs/content";

// Nimbus docs are agent-friendly by default. Set `audience: human` to flag a
// page that's written primarily for human readers. Every docs version shares
// these fields, so a frozen page validates the same way it did when current.
const schemaFields = {
  audience: z.literal("human").optional(),
};

export const collections = {
  // `latest`, built from develop.
  docs: defineCollection(docsCollection({ schemaFields })),
  // Frozen snapshot of the docs at the v1.11.0 release, served under /v1.11/.
  "docs-v1.11": defineCollection(docsCollection({ base: "docs-v1.11", schemaFields })),
  // The API reference, generated from the `api` entry in astro.config.ts.
  api: defineCollection(apiCollection()),
};

/**
 * Prepares the generated OpenAPI document for the API reference without
 * editing docs/oas/openapi.json, which `mise run generate` owns: it adds the
 * default local server, so request samples show a usable URL, and an
 * overview for the reference's home page.
 */
import type { ApiSpecTransform } from "@cloudflare/nimbus-docs/types";

// Caddy serves the API under /api on the deployment's UI_PORT (default 5714).
const LOCAL_SERVER = {
  url: "http://localhost:5714/api",
  description: "Local deployment on the default UI_PORT",
};

const OVERVIEW = `The QDash API reads and changes calibration data, workflows, and projects of one QDash deployment.

**Base URL.** Requests go to \`<deployment>/api\`, such as \`http://localhost:5714/api\` for a local deployment on the default \`UI_PORT\`. Interactive API docs are also served at \`/api/docs\` on each deployment.

**Authentication.** Send \`Authorization: Bearer <token>\`. Copy the token from **Settings → API Token**, or get it as \`access_token\` from \`POST /auth/login\`. A token acts with its user's [project role](/qdash/user-guide/projects-and-data-sharing/#choose-a-project-role).

**Project.** Project-scoped operations read the project from the \`X-Project-Id\` header; without it, the user's default project applies.

**Clients.** For application code, prefer the [Python SDK](/qdash/reference/clients/python/) or the [TypeScript SDK](/qdash/reference/clients/typescript/), which handle authentication, projects, and pagination.`;

export const apiOverview: ApiSpecTransform = (document) => ({
  ...document,
  info: { ...(document.info as Record<string, unknown>), description: OVERVIEW },
  servers: (document.servers as unknown[] | undefined)?.length ? document.servers : [LOCAL_SERVER],
});

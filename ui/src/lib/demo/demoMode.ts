/**
 * Whether this is the read-only static demo (`bun run build:demo`), which answers API requests
 * from a snapshot instead of a server. Vite replaces the variable at build time, so an ordinary
 * build drops every branch behind it.
 */
export const IS_DEMO_MODE = import.meta.env.VITE_DEMO_MODE === "true";

/** Where the demo sends visitors who want to run or change something. */
export const DEMO_SETUP_URL = "https://oqtopus-team.github.io/qdash/user-guide/setup/native/";

/** Shown whenever the demo refuses to change something. */
export const DEMO_READ_ONLY_MESSAGE =
  "Read-only demo mode — run QDash locally to execute workflows or save changes.";

/** Stands in for the session token; it is never sent anywhere. */
export const DEMO_ACCESS_TOKEN = "static-demo";

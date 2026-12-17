import { readRuntimeConfig } from "@/lib/runtimeConfig";

/**
 * Base URL of the QDash API. Caddy serves the API at /api on the UI's origin
 * (config/caddy/Caddyfile); the runtime config points the UI at another origin.
 */
export const API_BASE_URL = readRuntimeConfig().apiUrl;

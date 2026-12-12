/**
 * Deployment settings the UI reads when the page loads, not when it is built, so one
 * build serves every environment. The server writes them to `/runtime-config.js`, which
 * sets `window.__QDASH_CONFIG__` before the app starts.
 */
export interface RuntimeConfig {
  /** Environment name shown in the environment badge; empty hides the badge. */
  env: string;
  /** Theme used until the browser saves its own choice. */
  defaultTheme: string;
  /** Base URL of the QDash API. */
  apiUrl: string;
  /** Time zone every date in the UI is shown in. */
  timezone: string;
}

type BuildEnv = Partial<
  Record<"VITE_ENV" | "VITE_DEFAULT_THEME" | "VITE_API_URL" | "VITE_TIMEZONE", string>
>;

function windowConfig(): Partial<RuntimeConfig> | undefined {
  return typeof window === "undefined" ? undefined : window.__QDASH_CONFIG__;
}

/**
 * Read the runtime settings. Values from `/runtime-config.js` win; the build-time
 * `VITE_*` values and the defaults fill in what it leaves empty.
 */
export function readRuntimeConfig(
  config: Partial<RuntimeConfig> | undefined = windowConfig(),
  env: BuildEnv = import.meta.env,
): RuntimeConfig {
  return {
    env: config?.env || env.VITE_ENV || "",
    defaultTheme: config?.defaultTheme || env.VITE_DEFAULT_THEME || "light",
    apiUrl: config?.apiUrl || env.VITE_API_URL || "/api",
    timezone: config?.timezone || env.VITE_TIMEZONE || "Asia/Tokyo",
  };
}

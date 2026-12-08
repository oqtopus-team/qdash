/**
 * Deployment settings the UI reads when a request is served, not when `next build`
 * runs, so one image serves every environment.
 */
export interface RuntimeConfig {
  /** Environment name shown in the environment badge; empty hides the badge. */
  env: string;
  /** Theme used until the browser saves its own choice. */
  defaultTheme: string;
}

type RuntimeEnv = Record<string, string | undefined>;

/**
 * Read the runtime settings from server environment variables. The unprefixed names
 * win; the `NEXT_PUBLIC_*` names remain accepted for existing `.env` files.
 */
export function readRuntimeConfig(env: RuntimeEnv = process.env): RuntimeConfig {
  return {
    env: env.ENV || env.NEXT_PUBLIC_ENV || "",
    defaultTheme: env.DEFAULT_THEME || env.NEXT_PUBLIC_DEFAULT_THEME || "light",
  };
}

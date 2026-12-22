/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Build-time fallbacks for the settings `/runtime-config.js` provides at run time. */
  readonly VITE_API_URL?: string;
  readonly VITE_TIMEZONE?: string;
  readonly VITE_ENV?: string;
  readonly VITE_DEFAULT_THEME?: string;
  /** Set by Vitest while tests run. */
  readonly VITEST?: boolean | string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}

interface Window {
  /** Deployment settings that `/runtime-config.js` sets before the app starts. */
  __QDASH_CONFIG__?: Partial<import("@/lib/runtimeConfig").RuntimeConfig>;
}

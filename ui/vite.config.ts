import { existsSync } from "node:fs";
import { cp } from "node:fs/promises";
import { resolve } from "node:path";

import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import type { Plugin, PreviewServer, ViteDevServer } from "vite";
import { defineConfig } from "vite-plus";
import { fastForks } from "vitest-pool-fastforks";

/**
 * The settings `/runtime-config.js` hands the app, read from the environment of the
 * running server under the names config/caddy/entrypoint.sh reads in the image. The
 * unprefixed names win; the `NEXT_PUBLIC_*` names of existing `.env` files stay accepted.
 */
function runtimeConfigScript(env: NodeJS.ProcessEnv = process.env): string {
  const config = {
    env: env.ENV || env.NEXT_PUBLIC_ENV || "",
    defaultTheme: env.DEFAULT_THEME || env.NEXT_PUBLIC_DEFAULT_THEME || "light",
    apiUrl: env.API_URL || env.NEXT_PUBLIC_API_URL || env.VITE_API_URL || "/api",
    timezone: env.TIMEZONE || env.NEXT_PUBLIC_TIMEZONE || env.VITE_TIMEZONE || "Asia/Tokyo",
  };
  return `window.__QDASH_CONFIG__ = ${JSON.stringify(config)};\n`;
}

/** Serves `/runtime-config.js` from the dev and preview servers; Caddy serves it in production. */
function runtimeConfig(): Plugin {
  const serve = (server: ViteDevServer | PreviewServer) => {
    server.middlewares.use("/runtime-config.js", (req, res, next) => {
      if (req.method !== "GET" && req.method !== "HEAD") return next();
      res.setHeader("Content-Type", "application/javascript");
      res.setHeader("Cache-Control", "no-store");
      res.end(runtimeConfigScript());
    });
  };
  return {
    name: "qdash-runtime-config",
    configureServer: serve,
    configurePreviewServer: serve,
  };
}

/**
 * Answers `/api` and `/prefect` with 404 on the dev and preview servers. Caddy serves both
 * paths in front of the UI, so a request that reaches Vite was routed past Caddy; without this
 * the SPA fallback would answer it with index.html and a 200 status.
 */
function backendPathsNotFound(): Plugin {
  const serve = (server: ViteDevServer | PreviewServer) => {
    server.middlewares.use((req, res, next) => {
      const path = req.url?.split("?")[0] ?? "";
      if (!/^\/(api|prefect)(\/|$)/.test(path)) return next();
      res.statusCode = 404;
      res.setHeader("Content-Type", "application/json");
      res.end(
        JSON.stringify({ detail: "Not served by the UI; route /api and /prefect through Caddy." }),
      );
    });
  };
  return {
    name: "qdash-backend-paths-not-found",
    configureServer: serve,
    configurePreviewServer: serve,
  };
}

/**
 * The static demo (`VITE_DEMO_MODE=true`) has no server to write `/runtime-config.js`, and may be
 * hosted in a subdirectory, so index.html carries fixed settings instead of loading the script.
 */
function demoRuntimeConfig(): Plugin {
  const script = '<script src="/runtime-config.js" vite-ignore></script>';
  return {
    name: "qdash-demo-runtime-config",
    transformIndexHtml: {
      order: "pre",
      handler(html) {
        if (!html.includes(script)) {
          throw new Error("index.html no longer loads /runtime-config.js as the demo expects");
        }
        return html.replace(script, `<script>${runtimeConfigScript({}).trim()}</script>`);
      },
    },
  };
}

/**
 * Adds the API snapshot of `scripts/generate_demo_snapshot.py` to a demo build. It is over 100 MB
 * and stays out of `public/`, so no other build or dev server copies or serves it.
 */
function demoData(): Plugin {
  let source = "";
  let target = "";
  return {
    name: "qdash-demo-data",
    apply: "build",
    configResolved(config) {
      source = resolve(config.root, ".demo-data");
      target = resolve(config.root, config.build.outDir, "demo-data");
    },
    buildStart() {
      if (!existsSync(resolve(source, "manifest.json"))) {
        throw new Error(`No demo snapshot in ${source}: run scripts/generate_demo_snapshot.py`);
      }
    },
    writeBundle: () => cp(source, target, { recursive: true }),
  };
}

const isDemo = process.env.VITE_DEMO_MODE === "true";

// Vitest sets VITEST before it loads this file. Tests keep the plugin set they had under a
// separate Vitest config: route code splitting, the route tree generator, Tailwind, and the dev
// server middleware stay out of the test run.
const isVitest = Boolean(process.env.VITEST);
// Vite stores the dev command lock alongside optimized dependencies. Each managed
// instance has its own home even when two agents serve the same checkout.
const instanceHome = process.env.QDASH_HOME;

export default defineConfig({
  // Relative asset URLs work under any path, such as /qdash/demo/ on GitHub Pages.
  base: isDemo ? "./" : "/",
  cacheDir:
    !isVitest && instanceHome && process.env.UI_DEV_PORT
      ? `${instanceHome}/run/vite-cache`
      : undefined,
  // The router plugin generates the route tree and code-splits routes, so it runs before react().
  plugins: isVitest
    ? [react()]
    : [
        tanstackRouter({ target: "react", autoCodeSplitting: true }),
        react(),
        tailwindcss(),
        ...(isDemo ? [demoRuntimeConfig(), demoData()] : [runtimeConfig()]),
        backendPathsNotFound(),
      ],
  resolve: {
    tsconfigPaths: true,
  },
  build: {
    rolldownOptions: {
      output: {
        // Every page needs React and the TanStack router and query runtime. Their own chunks
        // keep the entry small and stay cached across app releases. Heavy libraries (Plotly,
        // Monaco, BlockNote, XYFlow, Mermaid) are left to dynamic imports, so they load only on
        // the pages that render them.
        codeSplitting: {
          groups: [
            {
              name: "vendor-react",
              test: /[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/,
            },
            {
              name: "vendor-tanstack",
              test: /[\\/]node_modules[\\/]@tanstack[\\/](history|query-core|react-query|react-router|router-core|store|react-store)[\\/]/,
            },
            // Only the pages with CDF or time-series charts load uPlot. Its own chunk stays cached when the
            // shared components it would otherwise be merged with change.
            {
              name: "vendor-uplot",
              test: /[\\/]node_modules[\\/]uplot[\\/]/,
            },
          ],
        },
      },
    },
  },
  server: {
    host: true,
    port: Number(process.env.PORT || process.env.UI_DEV_PORT || 5713),
    strictPort: true,
    // Caddy and Cloudflare Tunnel reach the dev server under their own host names.
    allowedHosts: true,
  },
  test: {
    // Vitest runs in CI must use the fast pool; local runs on an older Node.js fall back to
    // forks. Other config loaders such as knip and vp lint do not set VITEST, so they never
    // throw.
    pool: fastForks({ fallback: isVitest && process.env.CI ? "error" : "forks" }),
    setupFiles: ["./vitest.setup.ts"],
    // Node 25+ enables Web Storage by default, which shadows happy-dom's localStorage.
    execArgv: ["--no-experimental-webstorage"],
    // A followed link would make happy-dom fetch the page from localhost and move the URL;
    // tests stay on the page they rendered, as they did in jsdom.
    environmentOptions: {
      happyDOM: {
        settings: {
          navigation: { disableMainFrameNavigation: true, disableFallbackToSetURL: true },
        },
      },
    },
    projects: [
      {
        extends: true,
        test: {
          name: "dom",
          environment: "happy-dom",
          include: ["src/**/*.test.tsx"],
        },
      },
      {
        // Logic tests skip the happy-dom startup; a .test.ts that needs the DOM starts with
        // `// @vitest-environment happy-dom`.
        extends: true,
        test: {
          name: "node",
          environment: "node",
          include: ["src/**/*.test.ts"],
        },
      },
    ],
  },
  lint: {
    ignorePatterns: [
      "node_modules/**",
      "dist/**",
      "src/schemas/**",
      "src/client/**",
      "src/routeTree.gen.ts",
    ],
    options: {
      maxWarnings: 15,
    },
    plugins: ["typescript", "react"],
    rules: {
      "react/rules-of-hooks": "error",
      "react/exhaustive-deps": "warn",
      "typescript/no-explicit-any": "warn",
      "typescript/no-unused-vars": [
        "warn",
        {
          argsIgnorePattern: "^_",
          varsIgnorePattern: "^_",
        },
      ],
      "react/globals": "off",
      "react/immutability": "off",
      "react/incompatible-library": "off",
      "react/preserve-manual-memoization": "off",
      "react/purity": "off",
      "react/refs": "off",
      "react/set-state-in-effect": "off",
      "react/static-components": "off",
    },
    overrides: [
      {
        files: ["src/components/ui/**", "src/components/charts/**"],
        rules: {
          "no-restricted-imports": [
            "error",
            {
              patterns: [
                {
                  group: ["@/components/features/**", "@/features/**", "**/features/**"],
                  message:
                    "Primitives and charts must not depend on feature modules. Promote the shared piece into components/ui or components/charts, or pass it in through props.",
                },
              ],
            },
          ],
        },
      },
    ],
  },
  fmt: {
    ignorePatterns: [
      "dist/**",
      "**/*.md",
      "src/client/**",
      "src/schemas/**",
      "src/routeTree.gen.ts",
    ],
    printWidth: 100,
  },
});

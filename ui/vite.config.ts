import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import type { Plugin, PreviewServer, ViteDevServer } from "vite";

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

export default defineConfig({
  // The router plugin generates the route tree and code-splits routes, so it runs before react().
  plugins: [
    tanstackRouter({ target: "react", autoCodeSplitting: true }),
    react(),
    tailwindcss(),
    runtimeConfig(),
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
});

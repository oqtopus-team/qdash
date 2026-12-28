import { defineConfig } from "astro/config";
import tailwindcss from "@tailwindcss/vite";
import nimbus, {
  defineConfig as defineNimbusConfig,
} from "@cloudflare/nimbus-docs";
import { tableScroll } from "@cloudflare/nimbus-docs/markdown";

import { legacyRedirects } from "./src/integrations/legacy-redirects";
import { latestAlternates } from "./src/integrations/latest-alternates";
import { skillsBase } from "./src/integrations/skills-base";
import { apiOverview } from "./src/lib/api-overview";
import { markdownComponents } from "./src/lib/markdown-components";
import { mermaidFences } from "./src/lib/mermaid-fences";
import { rootPath, rootRedirects, versionFolderRedirects } from "./src/lib/latest-snapshot";
import { docsCurrentVersion, docsVersions, latestPages } from "./src/lib/versions";

const SITE = "https://oqtopus-team.github.io";
const DOCS_VERSIONS = docsVersions();
// The pages of the release at the root, or null when the root serves src/content/docs/.
const LATEST_PAGES = latestPages();
const BASE = "/qdash";

/**
 * Old page paths and where they live now (developer-guide/docs-guidelines,
 * Sidebar), site-relative and without the base. Astro writes a static
 * redirect page at `<path>/`; legacyRedirects adds `<path>.html`, the
 * form the VitePress site served. Community files and demo READMEs stay in
 * the repository, so their old pages lead to GitHub.
 */
const REDIRECTS: Record<string, string> = {
  "/architecture": "/developer-guide/architecture/",
  "/architecture/README": "/developer-guide/architecture/",
  "/architecture/cr-scheduler": "/developer-guide/architecture/cr-scheduler/",
  "/architecture/notes": "/developer-guide/architecture/notes/",
  "/architecture/one-qubit-ordering-plugins": "/developer-guide/architecture/one-qubit-ordering-strategies/",
  "/architecture/one-qubit-scheduler": "/developer-guide/architecture/one-qubit-scheduler/",
  "/architecture/provenance": "/developer-guide/architecture/provenance/",
  "/architecture/square-lattice-topology": "/developer-guide/architecture/square-lattice-topology/",
  "/development/agent-platform": "/developer-guide/agent/agentic-calibration/",
  "/development/api/design": "/developer-guide/api/design/",
  "/development/api/testing": "/developer-guide/api/testing/",
  "/development/copilot/architecture": "/developer-guide/agent/architecture/",
  "/development/copilot/knowledge-layout": "/developer-guide/agent/knowledge-layout/",
  "/development/copilot/llm-integration-patterns": "/developer-guide/agent/architecture/",
  "/development/copilot/sandbox": "/developer-guide/agent/workspace/",
  "/development/copilot/streaming": "/developer-guide/agent/chat-streaming/",
  "/development/copilot/tool-result-compression": "/developer-guide/agent/architecture/",
  "/development/credential-scan": "/developer-guide/conventions/credential-scan/",
  "/development/datetime": "/developer-guide/conventions/datetime/",
  "/development/development-flow": "/developer-guide/development-flow/",
  "/development/docs-guidelines": "/developer-guide/docs-guidelines/",
  "/development/logging": "/developer-guide/conventions/logging/",
  "/development/qid-validation": "/developer-guide/",
  "/development/setup": "/developer-guide/setup/",
  "/development/ui/architecture": "/developer-guide/ui/architecture/",
  "/development/ui/design-policy": "/developer-guide/ui/design-policy/",
  "/development/ui/guidelines": "/developer-guide/ui/guidelines/",
  "/development/ui/testing": "/developer-guide/ui/testing/",
  "/development/workflow/calibration-data-lifecycle": "/developer-guide/workflow/calibration-data-lifecycle/",
  "/development/workflow/calibration-pipeline": "/developer-guide/workflow/calibration-pipeline/",
  "/development/workflow/engine-architecture": "/developer-guide/workflow/engine-architecture/",
  "/development/workflow/frequency-parameter-policy": "/developer-guide/workflow/frequency-parameter-policy/",
  "/development/workflow/parameter-resolution": "/developer-guide/workflow/parameter-resolution/",
  "/development/workflow/quickstart": "/developer-guide/workflow/quickstart/",
  "/development/workflow/testing": "/developer-guide/workflow/testing/",
  "/getting-started/architecture": "/developer-guide/architecture/",
  "/getting-started/what-is-qdash": "/user-guide/what-is-qdash/",
  "/operator-guide": "/user-guide/",
  "/operator-guide/operations": "/user-guide/operations/",
  "/operator-guide/setup": "/user-guide/setup/",
  "/operator-guide/system-updates": "/user-guide/system-updates/",
  "/operator-guide/workflows": "/developer-guide/workflow/services/",
  "/reference/migration-project-scoped-calibration": "/user-guide/system-updates/",
  "/reference/migration-v1.8.0": "/user-guide/system-updates/",
  "/reference/data-models": "/reference/database-structure/",
  "/reference/database-documents-calibration": "/reference/database-structure/",
  "/reference/database-documents-collaboration": "/reference/database-structure/",
  "/reference/database-documents-execution": "/reference/database-structure/",
  "/reference/database-indexes": "/reference/database-structure/",
  "/developer-guide/api/endpoint-testing": "/developer-guide/api/testing/#test-an-endpoint",
  "/developer-guide/api/testing-endpoints": "/developer-guide/api/testing/#test-an-endpoint",
  "/developer-guide/architecture/one-qubit-ordering-plugins": "/developer-guide/architecture/one-qubit-ordering-strategies/",
  "/developer-guide/copilot/llm-integration-patterns": "/developer-guide/agent/architecture/",
  "/developer-guide/copilot/python-sandbox": "/developer-guide/agent/workspace/",
  "/developer-guide/copilot/sandbox": "/developer-guide/agent/workspace/",
  "/developer-guide/copilot/streaming": "/developer-guide/agent/chat-streaming/",
  "/developer-guide/copilot/tool-result-compression": "/developer-guide/agent/architecture/",
  "/developer-guide/copilot": "/developer-guide/agent/architecture/",
  "/developer-guide/copilot/agent-platform": "/developer-guide/agent/agentic-calibration/",
  "/developer-guide/agent/agent-platform": "/developer-guide/agent/agentic-calibration/",
  "/developer-guide/agent/calibration-session-audit": "/developer-guide/agent/calibration-sessions/#audit-and-decisions",
  "/developer-guide/copilot/agent-validation": "/developer-guide/agent/agent-validation/",
  "/developer-guide/copilot/agentic-calibration": "/developer-guide/agent/agentic-calibration/",
  "/developer-guide/copilot/architecture": "/developer-guide/agent/architecture/",
  "/developer-guide/copilot/calibration-sessions": "/developer-guide/agent/calibration-sessions/",
  "/developer-guide/copilot/chat-streaming": "/developer-guide/agent/chat-streaming/",
  "/developer-guide/copilot/evaluation": "/developer-guide/agent/evaluation/",
  "/developer-guide/copilot/extensions": "/developer-guide/agent/extensions/",
  "/developer-guide/copilot/knowledge-layout": "/developer-guide/agent/knowledge-layout/",
  "/developer-guide/copilot/model-configuration": "/developer-guide/agent/model-configuration/",
  "/developer-guide/copilot/packages": "/developer-guide/agent/packages/",
  "/developer-guide/copilot/workspace": "/developer-guide/agent/workspace/",
  "/developer-guide/ui/components": "/developer-guide/ui/guidelines/#keep-boundaries-explicit",
  "/developer-guide/ui/styling": "/developer-guide/ui/design-policy/#implement-styles",
  "/developer-guide/ui/typescript": "/developer-guide/ui/guidelines/#write-typescript",
  "/developer-guide/workflow/testing-components": "/developer-guide/workflow/testing/",
  "/developer-guide/workflow/testing-fixtures": "/developer-guide/workflow/testing/",
  "/user-guide/authentication": "/user-guide/authentication-and-users/",
  "/user-guide/calibration-data-sharing": "/user-guide/reviewing-results/#share-and-hand-off-a-result",
  "/user-guide/copilot": "/user-guide/ai-chat/",
  "/user-guide/cryo": "/user-guide/cryostats-and-cool-downs/",
  "/user-guide/permissions": "/user-guide/projects-and-data-sharing/#choose-a-project-role",
  "/user-guide/projects-and-sharing": "/user-guide/projects-and-data-sharing/",
  "/user-guide/roles-and-permissions": "/user-guide/projects-and-data-sharing/#choose-a-project-role",
  "/user-guide/setup/fake-backend": "/user-guide/setup/qubex-emulator/",
  "/user-guide/qdash-client": "/reference/clients/python/",
  "/user-guide/qdash-typescript-client": "/reference/clients/typescript/",
  "/user-guide/migrations/project-scoped-calibration": "/user-guide/system-updates/",
  "/user-guide/migrations/v1.8.0": "/user-guide/system-updates/",
  "/reference/openapi": "/api/",
  "/CONTRIBUTING": "https://github.com/oqtopus-team/qdash/blob/develop/docs/CONTRIBUTING.md",
  "/CODE_OF_CONDUCT": "https://github.com/oqtopus-team/qdash/blob/develop/docs/CODE_OF_CONDUCT.md",
  "/SECURITY": "https://github.com/oqtopus-team/qdash/blob/develop/docs/SECURITY.md",
  "/demos/README": "https://github.com/oqtopus-team/qdash/blob/develop/docs/demos/README.md",
  "/demos/video/README": "https://github.com/oqtopus-team/qdash/blob/develop/docs/demos/video/README.md",
};

const nimbusConfig = defineNimbusConfig({
  site: "https://oqtopus-team.github.io",
  title: "QDash",
  description: "Qubit Calibration Management Platform",
  locale: "en",
  github: "https://github.com/oqtopus-team/qdash",
  editPattern: "https://github.com/oqtopus-team/qdash/edit/develop/docs/{path}",
  socialImageAlt: "QDash documentation",
  head: [{ tag: "meta", attrs: { name: "theme-color", content: "#1f1fdd" } }],
  // `docs:prepare-versions` puts the newest release at the root, src/content/docs/
  // under /develop/, and older releases under /<version>/. Without it, the root
  // serves src/content/docs/ (developer-guide/docs-guidelines, Versions).
  versions: {
    current: docsCurrentVersion(),
    others: DOCS_VERSIONS,
    // Search covers only the root unless the reader is inside one of these.
    deprecated: DOCS_VERSIONS,
  },
  // github.io/.well-known belongs to the organization, not this project site.
  // Agent Skills from skills/ still publish, under /qdash/.well-known/agent-skills/.
  agents: { discovery: false },
  // Two readers, two guides (developer-guide/docs-guidelines). Each top-level
  // group is a section with its own rail. Docs Tooling and Community link to
  // files that stay in the repository: GitHub reads the community health
  // files from docs/.
  sidebar: {
    items: [
      {
        label: "User Guide",
        collapsed: false,
        items: [
          {
            label: "Get Started",
            collapsed: false,
            items: [
              { label: "Overview", link: "/user-guide/" },
              { label: "What is QDash", link: "/user-guide/what-is-qdash/" },
              { label: "Installation", link: "/user-guide/install/" },
              { label: "Run Your First Calibration", link: "/user-guide/first-calibration/" },
              { label: "Application Tour", link: "/user-guide/application-tour/" },
            ],
          },
          {
            label: "Run Calibrations",
            collapsed: false,
            items: [
              { label: "Running Calibrations", link: "/user-guide/running-calibrations/" },
              { label: "Creating Workflows", link: "/user-guide/creating-workflows/" },
              { label: "Manual Execution Rounds", link: "/user-guide/manual-execution-rounds/" },
              { label: "Task Parameters", link: "/user-guide/task-parameters/" },
              { label: "Cryostats and Cool-downs", link: "/user-guide/cryostats-and-cool-downs/" },
            ],
          },
          {
            label: "Review Results",
            collapsed: true,
            items: [
              { label: "Chip Overview", link: "/user-guide/overview/" },
              { label: "Dashboards", link: "/user-guide/dashboards/" },
              { label: "Metric Scripts", link: "/user-guide/metric-scripts/" },
              { label: "Data and Provenance", link: "/user-guide/data-and-provenance/" },
              { label: "Reviewing Results", link: "/user-guide/reviewing-results/" },
            ],
          },
          {
            label: "Use AI Assistance",
            collapsed: true,
            items: [
              { label: "Agent", link: "/user-guide/ai-chat/" },
              { label: "AI Evaluations", link: "/user-guide/ai-evaluations/" },
              { label: "Agent Calibration", link: "/user-guide/agent-calibration/" },
              { label: "Pi CLI", link: "/user-guide/pi-cli/" },
              { label: "Agent Integration", link: "/user-guide/agent-integration/" },
            ],
          },
          {
            label: "Collaborate and Manage Access",
            collapsed: true,
            items: [
              { label: "Projects and Data Sharing", link: "/user-guide/projects-and-data-sharing/" },
              { label: "Authentication and Users", link: "/user-guide/authentication-and-users/" },
            ],
          },
          {
            label: "Deploy and Operate",
            collapsed: true,
            items: [
              {
                label: "Setup & Configuration",
                collapsed: false,
                items: [
                  { label: "Docker Compose Setup", link: "/user-guide/setup/" },
                  { label: "Run Without Docker", link: "/user-guide/setup/native/" },
                  { label: "Qubex Emulator", link: "/user-guide/setup/qubex-emulator/" },
                  { label: "Qubex Backend", link: "/user-guide/setup/qubex-backend/" },
                  { label: "AI Setup", link: "/user-guide/setup/ai/" },
                ],
              },
              { label: "Operations", link: "/user-guide/operations/" },
              { label: "Device Gateway Export", link: "/user-guide/device-gateway-export/" },
              { label: "System Updates", link: "/user-guide/system-updates/" },
              { label: "Upgrade to v1.13", link: "/user-guide/upgrade-v1-13/" },
              { label: "Upgrade MongoDB", link: "/user-guide/mongodb-upgrade/" },
            ],
          },
        ],
      },
      {
        label: "Developer Guide",
        collapsed: false,
        items: [
          { label: "Overview", link: "/developer-guide/" },
          { label: "Architecture", link: "/developer-guide/architecture/" },
          { label: "Setup", link: "/developer-guide/setup/" },
          { label: "Container Images", link: "/developer-guide/wheel-images/" },
          { label: "Codebase", link: "/developer-guide/codebase/" },
          { label: "Commands", link: "/developer-guide/commands/" },
          { label: "Testing", link: "/developer-guide/testing/" },
          { label: "Development Flow", link: "/developer-guide/development-flow/" },
          { label: "Docs Guidelines", link: "/developer-guide/docs-guidelines/" },
          {
            label: "Conventions",
            collapsed: true,
            items: [
              { label: "Overview", link: "/developer-guide/conventions/" },
              { label: "Datetime Handling", link: "/developer-guide/conventions/datetime/" },
              { label: "Unit Handling", link: "/developer-guide/conventions/units/" },
              { label: "Logging", link: "/developer-guide/conventions/logging/" },
              { label: "Credential Scanning", link: "/developer-guide/conventions/credential-scan/" },
            ],
          },
          {
            label: "API",
            collapsed: true,
            items: [
              { label: "Overview", link: "/developer-guide/api/" },
              { label: "Design Guidelines", link: "/developer-guide/api/design/" },
              { label: "Contracts", link: "/developer-guide/api/contracts/" },
              { label: "Code Structure", link: "/developer-guide/api/structure/" },
              { label: "Testing", link: "/developer-guide/api/testing/" },
            ],
          },
          {
            label: "UI",
            collapsed: true,
            items: [
              { label: "Overview", link: "/developer-guide/ui/" },
              { label: "Architecture", link: "/developer-guide/ui/architecture/" },
              { label: "Guidelines", link: "/developer-guide/ui/guidelines/" },
              { label: "API Integration", link: "/developer-guide/ui/api-integration/" },
              { label: "Design Policy", link: "/developer-guide/ui/design-policy/" },
              { label: "Testing", link: "/developer-guide/ui/testing/" },
            ],
          },
          {
            label: "Workflow",
            collapsed: true,
            items: [
              { label: "Overview", link: "/developer-guide/workflow/" },
              { label: "Quickstart", link: "/developer-guide/workflow/quickstart/" },
              { label: "Engine Architecture", link: "/developer-guide/workflow/engine-architecture/" },
              {
                label: "Plugins",
                collapsed: true,
                items: [
                  { label: "Overview & Quickstart", link: "/developer-guide/workflow/plugins/" },
                  {
                    label: "Backends and Tasks",
                    link: "/developer-guide/workflow/plugins/backends-and-tasks/",
                  },
                  {
                    label: "Manifest and Resources",
                    link: "/developer-guide/workflow/plugins/manifest-and-resources/",
                  },
                  {
                    label: "Hooks, Routes, and Agent Tools",
                    link: "/developer-guide/workflow/plugins/extensions/",
                  },
                  {
                    label: "Deployment and Diagnostics",
                    link: "/developer-guide/workflow/plugins/deployment-and-diagnostics/",
                  },
                  { label: "Testing and Conformance", link: "/developer-guide/workflow/plugins/testing/" },
                  {
                    label: "Compatibility and Stability",
                    link: "/developer-guide/workflow/plugins/compatibility/",
                  },
                ],
              },
              { label: "Services", link: "/developer-guide/workflow/services/" },
              { label: "Task Calls", link: "/developer-guide/workflow/task-calls/" },
              { label: "Calibration Specs", link: "/developer-guide/workflow/calibration-pipeline/" },
              {
                label: "Calibration Data Lifecycle",
                link: "/developer-guide/workflow/calibration-data-lifecycle/",
              },
              { label: "Parameter Resolution", link: "/developer-guide/workflow/parameter-resolution/" },
              {
                label: "Frequency Parameter Policy",
                link: "/developer-guide/workflow/frequency-parameter-policy/",
              },
              { label: "Cross-Resonance Tasks", link: "/developer-guide/workflow/cross-resonance-tasks/" },
              { label: "Testing", link: "/developer-guide/workflow/testing/" },
            ],
          },
          {
            label: "Agent",
            collapsed: true,
            items: [
              { label: "Overview", link: "/developer-guide/agent/" },
              {
                label: "Core",
                collapsed: false,
                items: [
                  { label: "Architecture", link: "/developer-guide/agent/architecture/" },
                  { label: "Model Configuration", link: "/developer-guide/agent/model-configuration/" },
                  { label: "Chat Streaming", link: "/developer-guide/agent/chat-streaming/" },
                ],
              },
              {
                label: "Calibration",
                collapsed: true,
                items: [
                  { label: "Calibration Design", link: "/developer-guide/agent/calibration-design/" },
                  { label: "Agentic Calibration", link: "/developer-guide/agent/agentic-calibration/" },
                  { label: "Calibration Sessions", link: "/developer-guide/agent/calibration-sessions/" },
                  { label: "Agent Loop Validation", link: "/developer-guide/agent/agent-validation/" },
                  { label: "Calibration Evaluation", link: "/developer-guide/agent/evaluation/" },
                  { label: "Triage", link: "/developer-guide/agent/triage/" },
                ],
              },
              {
                label: "Runtime and Extensions",
                collapsed: true,
                items: [
                  { label: "Pi Packages", link: "/developer-guide/agent/packages/" },
                  { label: "Pi Extension Design", link: "/developer-guide/agent/extensions/" },
                  { label: "Knowledge Layout", link: "/developer-guide/agent/knowledge-layout/" },
                  { label: "Workspace", link: "/developer-guide/agent/workspace/" },
                ],
              },
            ],
          },
          {
            label: "Component Design",
            collapsed: true,
            items: [
              { label: "1-Qubit Scheduler", link: "/developer-guide/architecture/one-qubit-scheduler/" },
              {
                label: "Ordering Strategies",
                link: "/developer-guide/architecture/one-qubit-ordering-strategies/",
              },
              { label: "CR Scheduler", link: "/developer-guide/architecture/cr-scheduler/" },
              { label: "Square Lattice", link: "/developer-guide/architecture/square-lattice-topology/" },
              { label: "Notes", link: "/developer-guide/architecture/notes/" },
              { label: "Dashboards", link: "/developer-guide/architecture/dashboards/" },
              { label: "Metric Scripts", link: "/developer-guide/architecture/metric-scripts/" },
              { label: "Provenance", link: "/developer-guide/architecture/provenance/" },
              { label: "Python SDK", link: "/developer-guide/architecture/python-sdk/" },
              { label: "TypeScript SDK", link: "/developer-guide/architecture/typescript-sdk/" },
            ],
          },
          {
            label: "Reference",
            collapsed: true,
            items: [
              { label: "Overview", link: "/reference/" },
              { label: "Database Collections", link: "/reference/database-structure/" },
              { label: "OpenAPI", link: "/api/" },
              { label: "Python SDK", link: "/reference/clients/python/" },
              { label: "Python Client (Legacy)", link: "/reference/clients/python-client/" },
              { label: "TypeScript SDK", link: "/reference/clients/typescript/" },
              { label: "pi-qdash", link: "/reference/pi-qdash/" },
              { label: "pi-qcaleval", link: "/reference/pi-qcaleval/" },
              { label: "Task Method Sources", link: "/reference/task-method-sources/" },
            ],
          },
          {
            label: "Docs Tooling",
            collapsed: true,
            items: [
              { label: "Demo GIFs", link: "https://github.com/oqtopus-team/qdash/blob/develop/docs/demos/README.md" },
              { label: "Demo Video", link: "https://github.com/oqtopus-team/qdash/blob/develop/docs/demos/video/README.md" },
            ],
          },
          {
            label: "Community",
            collapsed: true,
            items: [
              { label: "Contributing", link: "https://github.com/oqtopus-team/qdash/blob/develop/docs/CONTRIBUTING.md" },
              { label: "Code of Conduct", link: "https://github.com/oqtopus-team/qdash/blob/develop/docs/CODE_OF_CONDUCT.md" },
              { label: "Security", link: "https://github.com/oqtopus-team/qdash/blob/develop/docs/SECURITY.md" },
            ],
          },
        ],
      },
    ],
    scope: "section",
  },
  // The API reference, served where its route file is (src/pages/api/ → /api).
  // The spec stays at docs/oas/openapi.json, where `mise run generate` writes it.
  // `tags` is a reserved top-level segment, so listTags gets its own route.
  // Every operation must keep an operationId: an operation the convention
  // cannot route uses it as its slug, so it pins today's URLs.
  api: [
    {
      collection: "api",
      label: "OpenAPI",
      spec: "./oas/openapi.json",
      requireOperationId: true,
      samples: { generate: ["curl", "python", "typescript"] },
      routes: {
        convention: "resource-action-v2",
        operations: { listTags: "tag/list" },
      },
    },
  ],
});

export default defineConfig({
  site: SITE,
  base: BASE,
  output: "static",
  // Tailwind v4 via its Vite plugin (the integration Astro recommends for
  // Tailwind v4 — replaces the PostCSS plugin, which doesn't build under
  // Astro 7's Vite 8 bundler).
  vite: {
    plugins: [tailwindcss()],
    build: {
      // Mermaid's core and parser chunks (~650 kB each) load only on pages
      // with a diagram, through the dynamic import in src/scripts/mermaid.ts.
      chunkSizeWarningLimit: 1024,
    },
  },
  // Hover-prefetch link targets so full-page navigations feel instant without
  // a client-side router.
  prefetch: {
    prefetchAll: true,
    defaultStrategy: "hover",
  },
  integrations: [
    nimbus(nimbusConfig, {
      // Frontmatter has to validate against the content schema for the page
      // to render properly, and broken internal links are 404s for readers.
      rules: {
        "nimbus/frontmatter-shape": "error",
        "nimbus/internal-link": "error",
      },
      // Behind a release at the root, src/content/docs/ is served only as its copy
      // src/content/docs-develop/, whose links lead to /develop/ and are checked there.
      collections: LATEST_PAGES ? { docs: { rules: { "nimbus/internal-link": "off" } } } : {},
      markdown: {
        mdastPlugins: [mermaidFences],
        // Wrap wide tables so they scroll instead of overflowing the page
        // (styled by `.nb-table-scroll` in src/styles/prose.css).
        hastPlugins: [tableScroll()],
        features: { headingAttributes: true },
        componentMap: markdownComponents,
      },
      // Adds the local server and the reference's overview to the generated spec.
      api: { api: { transform: apiOverview } },
    }),
    // Old page paths as redirect pages, with targets under the resolved base
    // (a `--base` override included).
    legacyRedirects({
      redirects: rootRedirects(REDIRECTS, LATEST_PAGES),
      // The release at the root also answers under its own version, such as /v1.12/.
      folders: versionFolderRedirects(docsCurrentVersion(), LATEST_PAGES),
      resolve: (path) => rootPath(path, LATEST_PAGES),
      exclude: ["api", ...DOCS_VERSIONS],
    }),
    latestAlternates(),
    // Agent Skills from skills/, served under the base (no origin root on GitHub Pages).
    skillsBase(),
  ],
});

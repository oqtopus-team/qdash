# QDash Agent Runtime

This directory holds the Bun service that runs QDash Agent conversations on Pi. Follow the
repository-root `AGENTS.md` for shared policies, checks, and commits. Read
[agent architecture](../docs/src/content/docs/developer-guide/agent/architecture.mdx),
[chat streaming](../docs/src/content/docs/developer-guide/agent/chat-streaming.mdx),
[pi extensions](../docs/src/content/docs/developer-guide/agent/extensions.mdx), and the
[package guide](../docs/src/content/docs/developer-guide/agent/packages.mdx) before changing the runtime.

## Ownership

- The runtime owns sessions, durable conversations, context assembly, streaming, Code Mode,
  and tool policy. QDash tools, skills, and calibration guidance belong in
  `packages/pi-qdash/` or `packages/pi-qcaleval/`, which also run under pi CLI.
- The API owns authentication, projects, and permissions. The runtime acts as the signed-in
  user through the token the API forwards on each turn.
- Shell and file operations run in the separate agent workspace, never in the runtime process.

## Layout

- `src/` keeps only the entrypoints: `server.ts` (HTTP service), `runtime.ts` (durable sessions),
  `local-cli.ts` (pi CLI with the Agent models), and `binary.ts` with its worker
  `codemode-worker.ts` (the standalone `qdash-agent-runtime`, below). Modules live in subdirectories by concern:
  `chat/` (turns, steering, branches, budgets, store identity), `tools/` (model-facing tools and
  tool policy, including Code Mode), `durable/` (pi-durable tool runs and waits), `context/`
  (prompt, page, knowledge, figure, and evaluation context), `presentation/` (event and view
  translation), `workspace/` (Agent workspace connection), `config/` (models, profiles,
  classifiers, bundled packages), and `server/` (request auth, HTTP helpers, and the route
  handlers `server.ts` binds).
- `sandbox/` is the Agent workspace server (the `agent-sandbox` container). `src/workspace/` is the
  runtime's client side of it; `sandbox/protocol.ts` is shared by both.
- `metric-runner/` is a separate container that runs the API's metric scripts. It is not part
  of the runtime process and shares no code with `src/`; it lives here only because it is built
  with Bun. See [`metric-runner/README.md`](metric-runner/README.md).
- `validation/` holds the fake-loop harness; `scripts/` holds runtime test tooling.

## Secrets

- Never put user access tokens, the API-to-runtime shared secret, or other internal
  credentials into model input, tool output, logs, or the SQLite conversation store.
- Keep tests and fixtures free of real credentials.

## Development

- Install dependencies from the repository root; the runtime shares a Bun workspace with the
  pi packages, `packages/agent-ui-spec/`, `clients/typescript/`, and `sdks/typescript/`. Import
  them by package name, never by a relative path outside `agent-runtime/`.
- Run `mise run build-client-ts` before running the runtime or its tests directly. Rebuild the
  runtime after changing a pi extension or skill so it bundles the new version.
- `mise run build-client-ts && mise exec -- bun agent-runtime/scripts/build-binary.ts` compiles `qdash-agent-runtime`, which `qdash server start` runs
  without Bun or a checkout. What `server.ts` reads from `packages/`, `config/agent/`, or
  `node_modules` at run time does not exist there: `binary.ts` embeds it through
  `src/config/runtime-assets.ts`, and `test/binary.test.mjs` compares both servers.
- Run `mise exec -- ./scripts/ci.sh ci-agent-runtime` for tests and typecheck, and `mise exec -- ./scripts/ci.sh ci-pi-packages` when a change
  also touches a pi package. Run `mise exec -- ./scripts/ci.sh lint-ts` (or `mise run lint`) to format and lint the runtime and the pi
  packages with the root `vite.config.ts` settings; `mise run check` fails on unformatted files.

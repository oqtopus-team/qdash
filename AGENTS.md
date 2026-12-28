# QDash Agent Guide

This file is the shared guide for coding agents working in this repository. It covers project-wide conventions only; keep it concise and update it when those conventions change. Package directories may add their own `AGENTS.md` with package-specific rules.

## Project Overview

QDash is a web platform for managing and monitoring qubit calibration workflows.

- Repository: `oqtopus-team/qdash`
- License: Apache 2.0
- Public docs: <https://oqtopus-team.github.io/qdash/>

## Architecture

- JS/TS toolchain: Vite+ (`vite-plus`, the `vp` CLI) builds and tests `ui/`, `clients/typescript/`, and `sdks/typescript/`, and lints and formats every TypeScript package. The root `vite.config.ts` holds the lint and format settings for the packages outside `ui/`; `ui/vite.config.ts` holds the UI's own. Import test APIs from `vite-plus/test`. `agent-runtime/` still runs and tests with Bun, and the pi packages test with `node --test`.
- Frontend: `ui/` is a Vite single-page app using React, TypeScript, TanStack Router, DaisyUI, TanStack Query, and Bun. It is a member of the root Bun workspace: install from the repository root, and put dependency `overrides` in the root `package.json`.
- Backend API: `src/qdash/api/` uses FastAPI with MongoDB/PostgreSQL-related services.
- Pi extensions: `packages/pi-qdash/` and `packages/pi-qcaleval/` share a root Bun workspace with `agent-runtime/`, `clients/typescript/`, and `sdks/typescript/`; install dependencies from the repository root. They remain independently published npm packages.
- Python plugins: `plugins/qdash-qubex/`, `plugins/qdash-qubex-emulator/`, and `plugins/qdash-slack/` are uv workspace members that register only through the `qdash.plugins` entry point with a `PluginSpec` from the plugin SDK (`sdks/plugin-python/`). Core installs them through the optional `qubex` and `slack` extras and never imports them. The Qubex backends ship their tasks and flow templates in their own packages. `plugins/qdash-qibocal-emulator/` and `plugins/qdash-tergite-emulator/` are outside the workspace and run their own tests: Backend CI runs their mocked suites, and `.github/workflows/plugin-emulators-real.yml` runs their `real_backend` tests in isolated environments with the Qibocal and tergite-tuner extras. `plugins/qdash-qm/` (Quantum Machines, native QUA programs and QuAM state) is experimental: it is verified only by its offline suite against fake QM and QuAM doubles, its interfaces may change without compatibility guarantees, and it stays out of `docs/` until it is validated on hardware. `plugins/qdash-qblox/` (Qblox Scheduler `HardwareAgent` schedules, with explicit `hardware` and `dummy` modes and replay data) is experimental on the same terms: offline suite against fake `qblox_scheduler` and qcodes doubles only, no compatibility guarantees, and out of `docs/` until validated on hardware. `plugins/qdash-laboneq/` (Zurich Instruments LabOne Q, native device setup descriptor and serialized QPU, explicit `hardware` and `emulation` modes) is experimental on the same terms: it is verified by its offline suite against a fake LabOne Q API and has not run on hardware, and its container, Compose, and hardware instructions live only in its `README.md`. All three are outside the workspace too, and Backend CI runs their offline suites. Never add those extras, the `qm-qua` and `quam` of `qdash-qm[worker]`, the `qblox-scheduler` and `qblox-instruments` of `qdash-qblox[worker]`, or the `laboneq` and `laboneq-applications` of `qdash-laboneq[worker]`, to the root workspace or to `backend-ci.yml`.
- Agent UI spec: `packages/agent-ui-spec/` is a private workspace package holding the `render_ui` catalog and validation; `ui/` and `agent-runtime/` both import it as `@oqtopus-team/agent-ui-spec`. TypeScript packages import each other by package name, never by relative paths that leave their own directory.
- Workflow engine: `src/qdash/workflow/` uses Prefect 3 and qubex.
- Shared data/model code lives under `src/qdash/common`, `src/qdash/datamodel`, `src/qdash/dbmodel`, and repository/service modules.

Read `docs/src/content/docs/developer-guide/architecture.mdx` and the more specific docs under `docs/src/content/docs/developer-guide/` before making broad changes.

## When to Read What

Before editing an area, read its `AGENTS.md` and the guides listed for the task. Area guides
add rules to this file; they do not replace it.

| Area or task trigger | Read first |
| --- | --- |
| Any file under `ui/` | `ui/AGENTS.md`, `docs/src/content/docs/developer-guide/ui/guidelines.mdx` |
| UI tests, accessibility checks | `docs/src/content/docs/developer-guide/ui/testing.mdx` |
| Any file under `src/qdash/api/` | `src/qdash/api/AGENTS.md`, `docs/src/content/docs/developer-guide/api/structure.mdx` |
| New or changed routes, schemas, operation IDs | `docs/src/content/docs/developer-guide/api/design.mdx` |
| Any file under `src/qdash/workflow/` | `src/qdash/workflow/AGENTS.md` |
| Task parameters, specs, or parameter overrides | `docs/src/content/docs/developer-guide/workflow/parameter-resolution.mdx` |
| `sdks/plugin-python/`, `src/qdash/common/plugins/`, or a core-to-plugin boundary | `docs/src/content/docs/developer-guide/workflow/plugins/compatibility.mdx` |
| Tasks or flow templates in `plugins/qdash-qubex/` | `.agents/skills/qubex-tasks/SKILL.md`, `docs/src/content/docs/developer-guide/workflow/plugins/backends-and-tasks.mdx` |
| Physical quantities, unit fields, unit conversion | `docs/src/content/docs/developer-guide/conventions/units.mdx` |
| Any file under `agent-runtime/` | `agent-runtime/AGENTS.md` |
| Any file under `packages/pi-qdash/` | `packages/pi-qdash/AGENTS.md` |
| Any file under `packages/pi-qcaleval/` | `packages/pi-qcaleval/AGENTS.md` |
| MongoDB collections, documents, migrations | `docs/src/content/docs/reference/database-structure.mdx` |
| Branches, commits, checks, pushes | `docs/src/content/docs/developer-guide/development-flow.mdx` |
| Any page under `docs/` | `docs/src/content/docs/developer-guide/docs-guidelines.mdx` |
| Docs site config, components, or Nimbus upgrades under `docs/` | `docs/AGENT.md` |

First-time setup is in `docs/src/content/docs/developer-guide/setup.mdx`.

## Generated Code

Do not manually edit generated files:

- `ui/src/client/`
- `ui/src/schemas/`
- `clients/typescript/src/generated/`
- `sdks/python/src/qdash/sdk/_generated/`
- `sdks/typescript/src/_generated/`
- `clients/python/src/qdash/client/services/models.py`
- `docs/oas/openapi.json`
- `deploy/compose.yaml` and `deploy/compose.{qm,qibocal-emulator,tergite-emulator}.yaml`: edit the root
  `compose.yaml` or `plugins/qdash-<name>/deploy/compose.yaml`, then run `mise exec -- ./scripts/generate.sh generate-deploy-bundle`

When backend API schemas or routes change, run `mise run generate` from the repository root to regenerate the OpenAPI document, clients, and SDKs.
SDK-only regeneration uses `mise exec -- ./scripts/generate.sh generate-python-sdk` or `mise exec -- ./scripts/generate.sh generate-typescript-sdk`; both require Node.js (`npx`) and Docker.

- SDK generation (`scripts/generate_python_sdk.py`, `scripts/codegen/`) is independent of the legacy
  `qdash-client` generator (`scripts/generate_python_client_models.py`). Do not couple SDK codegen
  or the SDK runtime to `qdash-client`, and do not refactor that deprecated client.
- Generated SDK types must not carry numeric collision suffixes (`ExecutionMode1`, `StepId2`), and
  `_authoring.py` defines no `RootModel` wrappers. Run `mise exec -- ./scripts/ci.sh check-sdk-codegen-quality` after a
  schema or codegen change.

## Parallel development with agents

Use a separate Git worktree for each agent editing independently. Each `mise run dev`
instance gets its own free ports, temporary database, and Vite cache. Instances in the
same checkout still reload each other's source edits.

1. Run `./scripts/bootstrap.sh` from each new worktree's root; after pulling updates in a trusted worktree, run `mise run sync`.
2. Start `mise run dev` in that worktree for hot reload and the simulated `demo-16q` chip.
   The saved `qubex_emulator_calibration` workflow runs on MUXes 0–3 in parallel when launched.
   Use `mise run dev -- --no-show-login` to hide the login when sharing or recording output.
3. Use the URL next to **Open QDash in your browser** for that instance. Keep its **Home**
   path with the URL so you can identify it later.
4. For browser checks with Computer Use, sign in at that URL with the temporary **User ID**
   and **Password** from the same terminal. If hidden, use `username` and `password` from
   that instance's `<Home>/config/admin-credentials.json`. Keep credentials out of chat,
   pull requests, and screenshots.
5. Stop your own instance with Ctrl-C in its terminal or `uv run qdash server stop --home <Home>`
   using its printed path. Stopping deletes its temporary data.

To verify a change without a terminal of its own, run `mise run dev-agent`: it starts the emulator
with made-up demo data in the background and prints its URLs and paths as JSON once it is ready.
`mise run dev-api` runs only the API in the foreground, with the demo chip but no results. Inspect an instance with
`uv run qdash server status --home <Home> --json` and `uv run qdash server logs --home <Home>`, get an
API token with `uv run qdash server dev-token --home <Home>`, and always stop it with
`qdash server stop`. `uv run qdash server exec --dev --demo-seeded -- <command>` runs one command
against an instance that it starts and stops. See the `dev-verify` skill
(`.agents/skills/dev-verify/SKILL.md`).

For a developer's persistent hardware lab, see [Lab setup](docs/src/content/docs/developer-guide/setup.mdx#persistent-lab).
`mise run lab` defaults to Qubex on first setup and installs the selected plugin into `<home>/venv/`.
Use `--init-only` to install without starting services. Use `qdash server list --all` to inspect
named server and Lab instances, and `--name NAME` with `mise run lab` or `qdash server start|status|stop`
to target the same instance (`qdash server start` uses `<home>/venv/` automatically when present). Confirm
the home, backend, chip, and target with the operator before hardware runs.
Lab data survives shutdown. Keep parallel agent tests on `mise run dev`.

Run `mise run check-core` or `mise run check-fast` in parallel while editing. Before pushing,
run `mise run check` in that worktree. It selects affected suites and scans for leaks.
Only full checks take turns across linked worktrees.

## Common Commands

Run commands from the repository root unless a directory is specified.

On the host, run tasks with the pinned mise toolchain (`mise run <task>`, after
`./scripts/bootstrap.sh`), and create commits the same way (`mise exec -- git commit`) so the leak
scans and pre-commit hook use the Betterleaks release pinned in `mise.toml` (mirrored by
`.devcontainer/Dockerfile`). Inside the DevContainer (where `mise` is not installed), run
`./scripts/ci.sh <task>` or `./scripts/generate.sh <task>` directly.
Any brief that delegates checks or commits must carry this requirement. If
`mise exec -- ./scripts/ci.sh check-betterleaks-version` (`./scripts/ci.sh check-betterleaks-version` in the
DevContainer) fails, fix the environment; do not bypass the hook or edit leak allowlists to silence
findings from another release.

`mise.toml` and `mise.lock` are the source of truth for tool versions; when you change a pin,
update the matching `.devcontainer/Dockerfile` ARG (enforced by
`tests/scripts/test_tool_versions.py`) and run `mise lock`. `mise run check-full` holds a mise task
lock shared by the repository's linked worktrees, so full checks take turns; calling
`./scripts/ci.sh check` directly bypasses it. `mise run check-core` takes no lock.

- Show common host entrypoints: `mise tasks` (defined in `mise.toml` and `mise/tasks/*.toml`); list all granular CI, test, lint, scan, and codegen tasks with `./scripts/ci.sh --list` and `./scripts/generate.sh --list` (run on the host via `mise exec -- ./scripts/ci.sh <task>` or `mise exec -- ./scripts/generate.sh <task>`)
- First-time setup after cloning or creating a worktree (trusts `mise.toml`, installs locked tools, workspace plugins/extras, and Git hooks): `./scripts/bootstrap.sh` (`./scripts/bootstrap.sh --core` for Core only without plugins)
- Synchronize the locked toolchain, workspace dependencies (all plugins and extras), and Git hooks after pulling: `mise run sync` (`mise run sync -- --core` for Core only)
- Core-only setup without plugins or Docker: `mise run setup`; add every plugin and extra: `mise exec -- ./scripts/ci.sh setup-plugins`
- Isolated per-worktree instance with API reload and Vite HMR, no Docker or `.env`: `mise run dev` (extra flags after `--`, such as `mise run dev -- --no-ui`; use `mise run dev-core` for a blank project without the emulator)
- Docker-free Core check without the Qubex plugins: `mise run check-core`
- Force all checks, serialized across worktrees: `mise run check-full`
- Start the full Docker Compose deployment: `mise run deploy-local`
- Start API only: `uvicorn src.qdash.api.main:app --reload`
- Start UI dev server: `mise run dev-ui` or `bun run dev` in `ui/`
- Generate API client: `mise run generate`
- Python tests: `mise run test`
- Fast Python test loop: `mise exec -- ./scripts/ci.sh test-fast`
- API tests: `mise exec -- ./scripts/ci.sh test-api`
- Workflow tests: `mise exec -- ./scripts/ci.sh test-workflow`
- UI tests: `mise run test-ui`
- Build the local TypeScript client: `mise run build-client-ts` (also runs before pi/runtime checks)
- TypeScript client checks: `mise exec -- ./scripts/ci.sh test-client-ts`
- Pi package tests and typecheck: `mise exec -- ./scripts/ci.sh ci-pi-packages`
- Agent runtime tests and typecheck: `mise exec -- ./scripts/ci.sh ci-agent-runtime`
- Python CI checks: `mise exec -- ./scripts/ci.sh ci`
- Fast changed-files check during development: `mise run check-fast`
- Preview the pre-push checks: `mise run check -- --dry-run`
- Lint and format all languages (auto-fix): `mise run lint`; per-area auto-fix: `mise exec -- ./scripts/ci.sh lint-python`, `mise exec -- ./scripts/ci.sh lint-ui`, `mise exec -- ./scripts/ci.sh lint-ts`; TypeScript check only: `mise exec -- ./scripts/ci.sh ci-ts-lint`
- UI production build: `mise exec -- ./scripts/ci.sh ci-ui-build` (`mise run build` builds Docker Compose images)
- Docs dev server: `mise run docs`
- Docs build: `mise exec -- ./scripts/ci.sh build-docs` (Nimbus on Astro; needs Node.js 22.23.4 or later, provided by mise)
- Docs checks: `mise run check-docs` (Nimbus check, lint, and type check after a build), `mise exec -- ./scripts/ci.sh check-docs-links`, `mise exec -- ./scripts/ci.sh check-docs-mermaid`
- GitHub Actions workflow checks (host mise, GitHub API): `mise run check-actions` (lint workflows and verify `actions.lock`), `mise run update-actions-lock` (regenerate `.github/workflows/actions.lock` after changing a `uses:` line)
- Optional local CodeQL (GitHub Code Quality) check, when the `codeql` CLI bundle is on `PATH`: `mise exec -- python3 scripts/code_quality_local.py`

## Plugin Compatibility Guardrails

The plugin system and `qdash-plugin-sdk` are experimental: until the contract stabilizes, a
release may change or remove SDK interfaces without backward compatibility. The reasons and
procedures are in `docs/src/content/docs/developer-guide/workflow/plugins/compatibility.mdx`.

- Core internals may change freely; the contract is only what `qdash.plugin_sdk` exports.
  Plugins import only `qdash.plugin_sdk`, and core never imports a plugin implementation.
- Prefer additive changes: add a backend feature as an optional `BackendCapability`, and give new
  event and model fields defaults. An intentional breaking change to the SDK is allowed while it is
  experimental: run `mise run update-plugin-sdk-api-baseline`, review the baseline diff, update the
  affected fixtures and tests under `tests/compatibility/`, and describe the migration in
  `CHANGELOG.md`.
- When core changes an object a plugin sees, adapt it on the core side
  (`src/qdash/workflow/backends/adapters.py`) instead of changing the contract.
- Preserve scientific semantics and units: a measured `0` stays a value, `None` means missing,
  and NaN or infinity is never coerced to `0`. `ParameterModel` rejects bools, NaN, infinity, and
  strings that parse to them (`"NaN"`, `"inf"`, `"1e9999"`); `PostProcessResult`,
  `TaskResultProcessor`, and `ResultSaver` validate outputs again, so a value changed after
  construction is still refused. Only a rejected `PostProcessResult` (non-empty
  `validation_error`) and legacy historical reads normalize such a value to `None`. Never mix
  values recorded in incompatible units.
- `PLUGIN_SDK_API_VERSION` changes only with the contract, independently of QDash releases. Keep
  `qdash-plugin-sdk` free of runtime dependencies beyond Pydantic and `typing-extensions`; a
  library it imports lazily and needs only for type checking belongs in
  `[dependency-groups].typecheck`, never in `[project].dependencies`.
- Never run `mise run update-plugin-sdk-api-baseline` or edit `tests/compatibility/` fixtures to hide
  a regression; change them only for a reviewed, intended contract change.
- Run `mise exec -- ./scripts/ci.sh check-plugin-sdk-api` and `mise exec -- ./scripts/ci.sh test-compatibility` after changing the SDK, the plugin
  registry, the event bus, the backend adapters, or a model plugins return. While the SDK is
  experimental, CI does not run the base-commit checks
  (`scripts/check_plugin_sdk_api.py --check --base-ref <base>` and
  `scripts/check_frozen_plugin_fixtures.py --base-ref <base>`); keep the scripts and their tests
  for when the plugin system stabilizes.

## Python Conventions

- Python supports `>=3.11,<3.14`.
- Use `uv run ...` for Python tooling when invoking commands directly.
- Ruff line length is 100. The project uses Ruff for linting and formatting.
- Type checking uses Astral's `ty` (`mise exec -- ./scripts/ci.sh ci-typecheck`). Keep types explicit when adding public helpers or cross-module interfaces.
- Tests use pytest. Many tests are designed to run in memory without MongoDB.
- The test tasks run pytest-xdist with `--dist loadgroup`, so tests must not depend on order or on sharing a process. A module that uses a `scope="module"` fixture sets `pytestmark = pytest.mark.xdist_group("<name>")` (enforced by `tests/infra/test_xdist_groups.py`).
- Ruff enforces rules agents often trip on: annotate functions (`ANN`); no `assert` in production code (`S101`); no `print` (`T20`); no commented-out code (`ERA`); pass logging arguments with `%s` instead of f-strings (`G`); chain re-raised errors with `raise ... from err` (`B904`, `TRY`); and FastAPI, pytest-style, and naming rules (`FAST`, `PT`, `N`). Fix the code rather than adding `# noqa`.
- Prefer structured contract types (Pydantic models, dataclasses, `TypedDict`, `Protocol`) over untyped `dict` values across repository, service, and workflow boundaries.
- Avoid changing `scripts` or generated requirement exports unless the task is specifically about those areas.
- Persistence uses the synchronous PyMongo + Pydantic ODM in `qdash.dbmodel.odm`. Import ODM primitives from there; Ruff `TID251` bans direct `bunnet` imports.
- Trust typed schemas and ODM documents. Do not add `getattr(obj, "field", None)` fallbacks for required fields; let contract mismatches fail fast.
- In API and workflow services, re-raise `AppError` (or `HTTPException` where still raised) before any broad `except Exception` handler. Catch `ImportError`, not `Exception`, around optional imports.
- Suppress a `ty` diagnostic only with a rule-scoped `# ty: ignore[<rule>]`, such as `# ty: ignore[missing-attribute]`. `ty` does not honor mypy-style `# type: ignore[<code>]`, and Ruff rule `PGH003` rejects a blanket `# type: ignore`.

## UI Conventions

- Use Bun in `ui/`.
- `ui/src/routes/` holds TanStack Router file routes only (`src/routeTree.gen.ts` is generated by `bun run routes:generate` and the Vite plugin). Keep route files thin: read params with `Route.useParams()` and pass them to a `*PageContent` component.
- Use named exports for components, hooks, utilities, and contexts; route files export `Route`.
- Link with TanStack Router's `Link` for a fixed route, or `AppLink` (`@/components/ui/AppLink`) for an href built at run time. Navigate with `useNavigate()`, read the query string with `useSearchParams` from `@/hooks/url-state/useSearchParams`, and render tests that need a router with `renderWithRouter` from `@/test/router`.
- Use imports from established aliases and locations, especially `@/contexts/*`, `@/hooks/url-state`, and `@/lib/utils/*`.
- Keep feature UI in `ui/src/features/<feature>/`. Keep `ui/src/components/` for shared cross-app UI: reusable primitives in `ui/src/components/ui/`, charts in `ui/src/components/charts/`, selectors in `ui/src/components/selectors/`, and layout in `ui/src/components/layout/`.
- Keep DaisyUI as the visual and theme foundation. Use the established Radix-based primitives in `ui/src/components/ui/` for interactions that need robust focus management, keyboard navigation, portals, dismissal, or collision-aware positioning.
- Do not treat Radix as a wholesale DaisyUI replacement. Prefer DaisyUI for buttons, cards, inputs, badges, tables, and semantic colors; add a headless primitive only when the interaction behavior requires it.
- Use TanStack Query for server state. Declare URL query state with route-level `validateSearch` (Zod) and `stripSearchParams(defaults)`, read and written through a `getRouteApi` hook in `ui/src/hooks/url-state/`. Bind a text input to a search param with `useSearchTextInput`.
- Derive values from props, URL params, or query data instead of mirroring them with `useState` and `useEffect`.
- Build multi-field forms with React Hook Form and a Zod schema through `@hookform/resolvers/zod`; mirror the backend schema's validation limits.
- When adding or changing a dialog, form, icon-only button, or other interactive structure, assert `expectNoA11yViolations()` from `@/test/a11y` in its Vitest test.
- Vitest runs `*.test.tsx` in `happy-dom` and `*.test.ts` in Node. Add `// @vitest-environment happy-dom` to a `.test.ts` file only when it needs the DOM or `renderHook`. Advance fake timers instead of waiting in real time.
- Keep `knip` clean, and do not add blanket lint, type, or `knip` suppressions.
- Avoid light-theme-only classes such as `bg-*-50` and `text-*-800`/`text-*-900`. Use DaisyUI semantic colors, or a translucent tint with `text-base-content`, so dark themes keep readable contrast.
- Do not erase types with `as unknown as`; align code with the generated OpenAPI client and SDK types.
- Use Lucide React icons where an icon is appropriate. Mark a leading or trailing icon in a labeled `.btn` with `data-icon="inline-start"` or `"inline-end"`; see the optical spacing rule in `docs/src/content/docs/developer-guide/ui/guidelines.mdx`.
- Follow `docs/src/content/docs/developer-guide/ui/guidelines.mdx` and `docs/src/content/docs/developer-guide/ui/design-policy.mdx` for implementation and visual design details.

## Documentation Conventions

- Follow `docs/src/content/docs/developer-guide/docs-guidelines.mdx` and use the `technical-docs` skill (`.agents/skills/technical-docs/SKILL.md`) to write, verify and review a page.
- Use the `document-changes` skill (`.agents/skills/document-changes/SKILL.md`) to audit a branch, pull request, commit, or working-tree diff for documentation impact before making documentation fixes.
- Start docs with a direct context sentence.
- Do not add manual tables of contents, summary sections, empty checklists, future-enhancement sections, or emoji.
- Link relevant docs inline instead of adding broad related-document lists.
- Do not restructure `docs/task-knowledge/`; those files have a fixed template consumed by the agent system.

## Git And PR Conventions

- Use Conventional Commits style: `<type>(<scope>): <summary>`.
- Types: `feat`, `fix`, `docs`, `style`, `refactor`, `test`, `ci`, `chore`.
- Scopes: use `api`, `workflow`, `ui`, `docs`, `infra`, or `repo` when clear.
- Keep commit titles short, specific, English, no emoji, and no trailing period.
- For PR text, follow `.github/pull_request_template.md` and `.github/instructions/pull-request-description-instructions.md`.
- Branches usually start from `develop`; common prefixes are `feature/`, `bugfix/`, and `hotfix/`.
- Before every push, including updates to an existing PR, run `mise run check` from the
  repository root (`./scripts/ci.sh check-affected` in the DevContainer) and require exit status 0.
  Use `mise run check-full` (`./scripts/ci.sh check` in the container) for risks beyond the selected suites.
  Focused tests, pre-commit hooks, and CI do not replace this gate. Follow the [pre-push procedure](docs/src/content/docs/developer-guide/development-flow.mdx#before-pushing).
- Stage intended new files before checking so the leak scan includes them. Fetch the
  PR target and use `LEAKS_BASE=origin/<target>` when it is not `develop`.
- Review any auto-fix changes from `mise run check` and include intended fixes in the
  commit. If you edit files afterward, rerun the pre-push check.
- If the check fails or cannot run, resolve the failure before pushing. If blocked,
  report the failed command and reason; do not push or claim validation succeeded.
- Record the command and result in the PR description and final handoff.

## Agent Working Rules

- Check `git status --short` before editing and do not revert unrelated user changes.
- Prefer existing project patterns and local helper APIs over new abstractions.
- Keep edits scoped to the requested area.
- Keep modules cohesive and split by responsibility when a file grows overly large (around 1,200 to 1,500 lines) rather than forcing awkward inlining to meet a hard line count.
- Keep comments and tests signal-rich: no `# Step N` narration, ASCII divider banners, `# Arrange / # Act / # Assert` boilerplate, or comments that restate JSX. Comment on why, not what.
- `tests/infra/test_code_quality_guardrails.py` ratchets per-file `as unknown as` casts in `_AS_UNKNOWN_AS_BASELINE`. Never raise a baseline; when you remove casts, lower or delete the file's entry in the same change.
- Keep `mise run check` output warning-free. Fix the cause of Python deprecation warnings, React warnings, and `knip` findings instead of adding blanket ignores or filters.
- If changing API contracts, update tests and regenerate the client.
- If changing UI behavior, add or adjust Vitest tests where practical and run the relevant UI checks.
- If changing workflow or repository behavior, run the matching Python tests.
- Mention any verification that could not be run and why.
- Keep personal model, provider, editor, and delegation preferences in user-level agent
  configuration, not in repository guidance.

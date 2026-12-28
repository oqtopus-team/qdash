# QDash API

This package holds the FastAPI backend. Follow the repository-root `AGENTS.md` for shared
policies, checks, and commits. Read [API structure](../../../docs/src/content/docs/developer-guide/api/structure.mdx)
for layer ownership, [API design](../../../docs/src/content/docs/developer-guide/api/design.mdx) for routes and
operation IDs, [API contracts](../../../docs/src/content/docs/developer-guide/api/contracts.mdx) for schemas, and
[API testing](../../../docs/src/content/docs/developer-guide/api/testing.mdx) for test patterns.

- Keep routers in `routers/` thin: parse HTTP input, inject dependencies, call a service,
  and return a schema. Register each router once in `app/router_registry.py` with its tag,
  prefix, and authentication policy.
- Inject services and repositories with `Depends` providers from `dependencies/`; do not
  construct them in a route.
- In a service, raise an `AppError` subclass from `lib/errors.py`, not `HTTPException`, and
  report unexpected failures with `OperationFailedError`. Keep `lib/errors.py` free of FastAPI
  imports; the response handler lives in `app/error_handlers.py`. See
  [API contracts](../../../docs/src/content/docs/developer-guide/api/contracts.mdx#raise-application-errors-from-services).
- Put `except AppError: raise` (or `except HTTPException: raise` in a service not yet migrated)
  before any broad `except Exception`. `tests/infra/test_code_quality_guardrails.py` fails on a
  broad handler that swallows one.
- Persist through `src/qdash/repository/`, and import shared ODM types such as
  `SortDirection` from `qdash.repository.types`. Only the database bootstrap in `db/` imports
  `qdash.dbmodel`; `tests/infra/test_api_import_boundaries.py` enforces it. Never import
  `bunnet`; Ruff `TID251` rejects it.
- Call Prefect only from `adapters/prefect/`. Services depend on the protocols in
  `services/orchestration.py` and take an implementation as a constructor argument.
  `tests/infra/test_api_import_boundaries.py` enforces both rules.
- Agent, chat, AI triage, and Pi evaluation services live in `services/agent/`. No service
  outside it imports `qdash.api.services.agent`, not even lazily or under `TYPE_CHECKING`;
  `tests/infra/test_api_import_boundaries.py` enforces it with no allowlist. Put shared
  primitives in the core (such as `services/calibration_session/`) or inject agent behavior
  through a protocol wired in `dependencies/`.
- Split a growing service into a package, such as `services/execution/` or
  `services/agent/parameter_update/`, with one module per responsibility and the same public
  contract. Pass Pydantic models, dataclasses, or `TypedDict` values between layers instead of
  untyped dicts.
- `lib/task_catalog/` parses calibration task source with `ast` and never imports it. Keep its
  parsing rules and the task declarations in step. The API serves the tasks of a plugin's
  bundled task package from the generated catalog the plugin ships (its manifest's
  `bundled_task_catalog_resolver`, such as `qdash_qubex/task_catalog.json`) and never reads
  those sources at runtime; it parses sources only from a custom
  `CALIB_TASKS_PATH` (full replacement), from the plugin modules a backend's `task_modules`
  and `qdash.plugins` task specs name (located by `lib/task_catalog/plugins.py` without
  importing them), and from `CALIB_TASKS_EXTRA_PATHS` directories. `lib/task_catalog/overlay.py`
  layers plugins and then extra directories over the base tasks with the workflow loader's rules.
  Regenerate the plugin catalogs with `mise exec -- ./scripts/generate.sh generate-task-catalog`. Core ships no task catalog
  and no backend-specific chip templates: chip directories and seed parameter files go through
  the backend manifest's `ChipSetupSpec` and `SeedImportSpec`.
- Store and return physical quantities in the canonical units in
  [Units](../../../docs/src/content/docs/developer-guide/conventions/units.mdx); convert only at boundaries.

## Contract changes

After changing a route, schema, or operation ID, run `mise run generate` from the repository root
and review the regenerated OpenAPI document, UI client, TypeScript client, and SDKs. Never edit
those generated files by hand.

Run `mise exec -- ./scripts/ci.sh test-api` for API tests and follow the root pre-push procedure before pushing.

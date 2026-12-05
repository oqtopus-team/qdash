# Codebase Map

QDash keeps application code and generated clients in the following areas.

| Area | Path | Notes |
| --- | --- | --- |
| UI | `ui/` | Next.js, React, TypeScript, DaisyUI, TanStack Query |
| API | `src/qdash/api/` | FastAPI routers, services, schemas, middleware |
| Workflow | `src/qdash/workflow/` | Prefect flows, deployment service, user flow worker, scheduler, task execution |
| Shared model/repository code | `src/qdash/common/`, `src/qdash/datamodel/`, `src/qdash/dbmodel/`, `src/qdash/repository/` | Shared config, document models, repositories |
| Python client | `clients/python/` | `qdash-client`: typed client package and service wrappers |
| Python SDK | `sdks/python/` | `qdash-sdk`: self-contained Fern API client with calibration, workflow, and dashboard helpers |
| TypeScript client | `clients/typescript/` | Independently published client for existing applications |
| TypeScript SDK | `sdks/typescript/` | `@oqtopus-team/qdash-sdk`: self-contained Fern API client with calibration, workflow, dashboard, and result helpers; used by pi-qdash |
| Agent runtime | `agent-runtime/` | Agent sessions and host integration for pi tools |
| Pi extensions | `packages/pi-qdash/`, `packages/pi-qcaleval/` | Independently published tools and skills |

The runtime, TypeScript client and SDK, and pi extensions share the root Bun workspace and
`bun.lock`. The UI and docs keep separate installs. See [Pi Packages](./agent/packages.md)
for setup and [Pi Extension Design](./agent/extensions.md) for extension boundaries.

## Generated Files

Do not manually edit:

- `ui/src/client/`
- `ui/src/schemas/`
- `clients/typescript/src/generated/`
- `sdks/python/src/qdash/sdk/_generated/`
- `sdks/typescript/src/_generated/`
- `docs/oas/openapi.json`

When API schemas or routes change, run:

```bash
task generate
```

## Runtime Paths

Host-side development and Docker containers see different absolute paths. Use the shared runtime
path helpers in `src/qdash/common/config/path_resolver.py` instead of adding local path fallbacks
inside individual services.

Important mounted paths:

- `src/qdash` ↔ `/app/qdash` in the Python services; the API, deployment service, and worker
  also mount the SDK's `qdash/calibration` over it. Their Dockerfiles set `PYTHONPATH` and the
  working directory
- `CALIB_DATA_PATH` ↔ `/app/calib_data`
- `CONFIG_PATH` ↔ `/app/config/qubex-config` for the Qubex backend configuration repository/data
- `CALIB_TASKS_PATH` ↔ `/app/qdash/workflow/calibtasks` in the API container; Compose still
  accepts the earlier `CALIBTASKS_PATH`

QDash application configuration is separate from `CONFIG_PATH` and lives under `config/app`,
`config/domain`, and `config/agent`.

# Metric Runner

The metric runner is the `metric-runner` container that validates and evaluates the API's
metric scripts. It is a separate service from the Agent Runtime: it holds no QDash credentials,
has no network, and reads data only through the API's broker over a Unix socket. The design is
in [metric scripts](../../docs/src/content/docs/developer-guide/architecture/metric-scripts.mdx).

| File | Role |
| --- | --- |
| `server.ts` | Container entrypoint (PID 1) |
| `runner.ts` | Job supervision, per-slot users, and resource limits |
| `protocol.ts` | Wire format shared with `qdash.api.metric_runtime.executor` |
| `Dockerfile` | Image built from the repository root by `compose.yaml` |
| `requirements.txt` | Python packages for the metric worker |

The runner uses only `node:` modules, so it shares no code or dependencies with
`agent-runtime/src/`. It stays under `agent-runtime/` because it is built with Bun and its tests
run in `mise exec -- ./scripts/ci.sh ci-agent-runtime`. `compose.yaml` builds the image from
`agent-runtime/metric-runner/Dockerfile`, and deployment overrides that extend it name the same
path, so keep the directory where it is.

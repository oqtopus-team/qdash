# Deploy QDash from Prebuilt Images

This directory runs QDash from published container images, without a repository checkout or
a local build. The repository-root `compose.yaml` remains the development stack.

> [!WARNING]
> **Under construction.** This bundle is not ready for production or general use yet: the
> prebuilt `ghcr.io/oqtopus-team/qdash-*` container images are not published yet. Continue
> to use the repository-root `compose.yaml` until image publishing is enabled.

## Start QDash

Copy `compose.yaml` and `.env.example` to a directory on the host, then create `.env`:

```bash
cp .env.example .env
```

Edit `.env`: set `QDASH_VERSION` to a release, replace every `change-me` value, and set
`CLIENT_URL` to the address browsers use. Then start the stack:

```bash
docker compose up -d
```

Open `CLIENT_URL` (by default <http://localhost:5714>) and sign in with
`QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD`.

Data lives under this directory by default: `mongo_data/`, `postgres_data/`, and
`calib_data/`. Set `MONGO_DATA_PATH`, `POSTGRES_DATA_PATH`, and `CALIB_DATA_PATH` in `.env`
to keep it elsewhere.

## Enable Optional Services

Optional services run only when their Compose profile is enabled:

| Profile | Services | Requires |
| --- | --- | --- |
| `agent` | AI Agent runtime and its workspace | Model keys or endpoints in `.env` |
| `tunnel` | Cloudflare Tunnel | `TUNNEL_TOKEN` in `.env` |

Pass the profiles on every command, or set them once in `.env`:

```bash
docker compose --profile agent --profile tunnel up -d
# or, in .env: COMPOSE_PROFILES=agent,tunnel
```

Without the `agent` profile, QDash runs normally; only the Agent features are unavailable.

## Mount Your Configuration

The images include the default QDash configuration. Operators supply the rest:

- **qubex configuration.** Place the qubex-config checkout at `./qubex-config`, or set
  `CONFIG_PATH`. The `api` and `user-flow-worker` services mount it.
- **Custom calibration tasks.** Uncomment the `./calibtasks` mount in `api` and
  `user-flow-worker`, and the `CALIB_TASKS_PATH` setting in `api`. The directory replaces the
  built-in tasks, so start from a copy of `src/qdash/workflow/calibtasks` of the same release.
  Without `CALIB_TASKS_PATH`, the API lists the built-in tasks from its packaged catalog even
  when the worker runs custom ones.
- **Configuration overrides.** Mount single files over `/app/config/...`, as the commented
  example in `api` shows. Mount agent settings over `/app/config/agent` in `agent-runtime`.
- **QuEL hardware credentials.** Uncomment the `quelware-client` mount in
  `user-flow-worker`.

## Upgrade

Set `QDASH_VERSION` in `.env` to the new release, then pull and restart:

```bash
docker compose pull
docker compose up -d
```

The `api` service applies pending database migrations when it starts, before it accepts
requests, and `user-flow-worker` waits until `api` is healthy. A failed migration stops `api`;
`docker compose logs api` shows the cause. Back up `mongo_data/` before upgrading. Keep `MONGO_VERSION` at the release
that wrote the data; upgrade MongoDB separately.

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
- **Custom calibration tasks.** Put the tasks in `./plugins/calibtasks/<backend>/`, such as
  `./plugins/calibtasks/qubex/check_lab_rabi.py`. Uncomment the `./plugins/calibtasks` mount in
  `api` and `user-flow-worker`, and set `CALIB_TASKS_EXTRA_PATHS=/app/plugins/calibtasks` in
  `.env`. Both services add these tasks to the built-in ones; a task with a built-in task's name
  replaces it. List the task in `config/app/plugins.yaml` to enable it.
- **Replacing the built-in tasks (legacy).** Uncomment the `./calibtasks` mounts and the
  `CALIB_TASKS_PATH` setting in `api`. Because this directory replaces the built-in task catalog,
  populate it with a complete task tree for the deployed release (prefer `CALIB_TASKS_EXTRA_PATHS`
  above when adding custom tasks).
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
`docker compose logs api` shows the cause. Back up `mongo_data/` before upgrading.

Saved flows, including their source, are stored in MongoDB, so backing up `mongo_data/` backs
them up too. No volume holds flow files; the worker reads each flow's source from MongoDB before
it runs. Keep `MONGO_VERSION` at the release
that wrote the data; upgrade MongoDB separately.

A release that reads `config/app/plugins.yaml` no longer reads `config/app/backend.yaml`. The
image ships its own `plugins.yaml`, so a file mounted over `/app/config/app/backend.yaml` is
ignored after the upgrade: mount it over `/app/config/app/plugins.yaml` instead.

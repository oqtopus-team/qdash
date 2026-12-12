# Deploy QDash from Prebuilt Images

This directory runs QDash from published container images, without a repository checkout or
a local build. The repository-root `compose.yaml` remains the development stack.

## Start QDash

The [`qdash` CLI](../cli/README.md) writes these two files with generated passwords, checks the
host, and starts the stack: `qdash init ~/qdash`, then `qdash up ~/qdash`. To set them up by
hand, copy `compose.yaml` and `.env.example` to a directory on the host, then create `.env`:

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
- **Configuration overrides.** Put only the files you change under `./config`, at the path
  they have in the image, such as `./config/app/settings.yaml` or `./config/agent/chat.yaml`.
  `api`, `user-flow-worker`, and `agent-runtime` mount the directory read-only at
  `/app/config.d` and merge each settings file over the image's file: keys you do not set
  keep their defaults, and lists replace the default list. A file under `domain/topologies/` or
  `app/logging/` replaces the image's file of the same name. Set `QDASH_CONFIG_OVERRIDE_PATH` in `.env`
  to use another directory, and restart the services after a change.
- **QuEL hardware credentials.** Mount the `quelware-client` directory into
  `user-flow-worker` from `compose.override.yaml`, which Docker Compose reads next to
  `compose.yaml` and an upgrade keeps:

  ```yaml
  services:
    user-flow-worker:
      volumes:
        - ~/.config/quelware-client:/root/.config/quelware-client:ro
  ```

## Switch Between Source and Prebuilt Images in a Checkout

In a repository checkout, the two stacks share `.env` and the host data directories, so you can
switch between them without moving data. `task deploy-local` builds the images from source and
mounts it (the repository-root `compose.yaml`); `task deploy-image` runs this `compose.yaml`
with the repository root as the project directory:

```bash
task deploy-image    # prebuilt images, same .env and data
task deploy-local    # back to the source stack
```

Keep `ENV`, `CONFIG_PATH`, and `QDASH_CONFIG_OVERRIDE_PATH` set in `.env`, as the repository's
`.env.example` does: the two files default the paths differently, and the same `ENV` makes
each switch replace the other stack's containers instead of starting a second project. The
source stack runs the Agent without a profile; set `COMPOSE_PROFILES=agent` to keep it with the
prebuilt images. Switching to a checkout older than the image release can fail when the newer
release has already migrated the database.

To leave the checkout for a standalone installation, use `qdash init --from` (see
`cli/README.md`).

## Upgrade

Replace `compose.yaml` with the one of the new release, keeping local changes in
`compose.override.yaml`. Set `QDASH_VERSION` in `.env` to the new release, then pull and restart:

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

A release that reads `config/app/plugins.yaml` no longer reads `config/app/backend.yaml`.
Rename `./config/app/backend.yaml` to `./config/app/plugins.yaml`; the services refuse to start
while only the legacy name exists.

A release that names the Agent workspace service `agent-sandbox` replaces `agent-exec` and its
volumes. Run `docker compose up -d --remove-orphans` once to stop the old container, and remove
the old `agent-exec-workspace` and `agent-exec-socket` volumes when you no longer need their
files.

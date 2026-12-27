# Deploy QDash from Prebuilt Images

This directory runs QDash from published container images, without a repository checkout or
a local build. In a checkout, the repository-root `compose.yaml` describes the same services, and
`compose.build.yaml` in this directory builds them from source; a prebuilt installation needs
neither.

Prebuilt image deployment is a preview in v1.12, for staged evaluation. The standard images omit
the Qubex emulator, which needs a
[source build](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-emulator/). Until it stabilizes, deploy production and laboratory hardware
installations from a source checkout with `task deploy-local` or `task deploy`, as
[Setup](https://oqtopus-team.github.io/qdash/user-guide/setup/#run-from-a-source-checkout)
describes.

## Start QDash

Download this directory's `compose.yaml` and `.env.example` from the release you deploy (the
`vX.Y.Z` tag) into a directory on the host, saving `.env.example` as `.env`, and create the data
directories so Docker does not create them owned by root:

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.yaml
curl -fsSL -o .env https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/.env.example
mkdir -p data/mongo data/postgres data/calib data/plugins/qubex config.d
```

Releases include these files from v1.12.0. For the develop build, download them from `develop`
instead of `vX.Y.Z` and set `QDASH_VERSION=beta`, the images built from `develop`.

Edit `.env`: set `QDASH_VERSION` to the release and replace every `change-me` value.
`QDASH_PORT` (default `5714`) is the one port browsers open; set `CLIENT_URL` only when they
reach QDash at another address, such as through a tunnel or a reverse proxy.
The example selects `qubex` for real hardware. The standard images omit the Qubex emulator.
If your installation uses `qubex_emulator`, keep that setting and build from a
[source checkout](../README.md#deploy-with-docker-compose) before upgrading.

Start the stack after preparing the hardware configuration:

```bash
docker compose up -d
```

Open `CLIENT_URL`, or `http://localhost:<QDASH_PORT>` (by default <http://localhost:5714>), and sign in with
`QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD`.

Data lives under `data/` in this directory by default: `data/mongo/`, `data/postgres/`, and
`data/calib/`. Set `MONGO_DATA_PATH`, `POSTGRES_DATA_PATH`, and `CALIB_DATA_PATH` in `.env`
to keep it elsewhere.

An installation created before the `data/` layout keeps its data in `mongo_data/data/db/`,
`postgres_data/`, `calib_data/`, and `qubex-config/`. Unless `.env` sets the variables to those
directories, Compose now mounts the new, empty ones. Move them with the release's
`scripts/migrate-layout.sh`, which needs only bash, with the stack stopped:

```bash
docker compose down
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/scripts/migrate-layout.sh
bash migrate-layout.sh --dry-run
bash migrate-layout.sh --execute
```

The script never overwrites a non-empty destination, rewrites the old default paths in `.env`
after saving it as `.env.bak`, and prints the `sudo mv` commands for a directory it cannot move.
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/#move-data-to-the-data-layout)
has the details.

Before you start, or when the stack does not start, check the settings with the `qdash` command
inside the image. The host needs no Python, and `--no-deps` keeps the databases stopped. Images
after v1.12 include the command; for a v1.12 image, run only `docker compose config --quiet`:

```bash
docker compose config --quiet
docker compose run --rm --no-deps api qdash server config validate --external --no-ui
```

[Operations](https://oqtopus-team.github.io/qdash/user-guide/operations/) covers logs, restarts,
stopping, and how to read the commit of a running image.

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

## Try an Emulator Plugin Backend

Two Compose overlays add an experimental emulator backend to this stack, so you can run a
calibration flow without hardware or a Qubex configuration:

| Overlay | Backend | Worker service | What it runs |
| --- | --- | --- | --- |
| `compose.qibocal-emulator.yaml` | `qibocal_emulator` | `qibocal-worker` (Python 3.12) | [Qibocal](https://github.com/qiboteam/qibocal) protocols on a built-in Qibolab emulator |
| `compose.tergite-emulator.yaml` | `tergite_emulator` | `tergite-worker` (Python 3.13, `linux/amd64`) | [Tergite Tuner](https://github.com/tergite/tergite-tuner) nodes in dummy measurement mode |

Each overlay is a single file that pulls two images published with QDash under the same
`QDASH_VERSION` tag: an `api` image that adds the plugin's base package to `qdash-api`, so the
Workflow Editor offers the backend's template, and the backend's worker. It needs no repository
checkout and builds nothing. It makes the backend the default (`DEFAULT_BACKEND`) and carries
its `app/plugins.yaml` inline (Compose `configs:`), which puts the backend on the worker's own
Prefect work pool. That file is mounted at `/app/emulator-config` and replaces `./config.d` as the
[configuration override](#mount-your-configuration) directory (`QDASH_CONFIG_OVERRIDE_DIR`).

Releases include the overlays from v1.12.0. In the directory with `compose.yaml` and `.env` from
[Start QDash](#start-qdash), download one overlay from the same ref as those files (`vX.Y.Z`, or
`develop` for the `beta` images):

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.qibocal-emulator.yaml
# or
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.tergite-emulator.yaml
```

Keep the `QDASH_VERSION` you set in `.env`, which tags the overlay's images too. Then start the
stack with the overlay:

```bash
docker compose -f compose.yaml -f compose.qibocal-emulator.yaml up -d
# or
docker compose -f compose.yaml -f compose.tergite-emulator.yaml up -d
```

The Tergite worker image is `linux/amd64` only, so on an arm64 host, such as Apple silicon, it
runs under emulation and is slower. Open <http://localhost:5714>, sign in, and select
**Create a chip** on **Home**. After the chip is created, the guide opens **New Flow**: choose
**Qibocal Emulator Calibration** or **Tergite Emulator Calibration** under **Template**, save
the flow, and select **Execute**. The backend's worker runs it on MUX 0 to 3 (qubits 0 to 15) of
the chip by default.

Pass the same `-f` options to every `docker compose` command of the stack, such as `logs` and
`down`, or set them once in `.env` with `COMPOSE_FILE=compose.yaml:compose.qibocal-emulator.yaml`.
With `QDASH_VERSION=beta`, pick up newer images with
`docker compose -f compose.yaml -f compose.<name>-emulator.yaml pull` and then `up -d` with the
same options.

Use one backend overlay at a time, `compose.qm.yaml` included. Each replaces the `api` image and
`DEFAULT_BACKEND`, so with two, only the last one's API would run. Docker Compose itself accepts
the combination; the deploy tasks of a checkout refuse it.

Each file is an identical copy of `plugins/qdash-<name>/deploy/compose.yaml`, which a checkout
runs from the repository root. To build the rest of the stack from source, put
`deploy/compose.build.yaml` before the overlay, never after it:

```bash
docker compose -f compose.yaml -f deploy/compose.build.yaml \
  -f plugins/qdash-qibocal-emulator/deploy/compose.yaml up -d --build
```

`api` and the backend's worker still run the published images there. Two variables look alike:

| Variable | Used for | Values |
| --- | --- | --- |
| `QDASH_VERSION` | Tag of the published images the overlay pulls | `beta`, `latest` (default), or a release such as `1.13.0` |
| `QDASH_WHEEL_VERSION` | Optional version of the QDash wheels `deploy/compose.build.yaml` builds | A PEP 440 version such as `1.13.0+local`; unset, the build derives one |

To test changes to a plugin, build its images from a checkout under the names the overlay pulls,
such as `ghcr.io/oqtopus-team/qdash-qibocal-emulator-worker:beta`, as the plugin's README
describes (`plugins/qdash-qibocal-emulator/README.md`). `docker compose up -d` runs an image that
is already present and pulls only a missing one; `docker compose pull` replaces the local build
with the published image.

## Connect a Quantum Machines Cluster

The `compose.qm.yaml` overlay adds the experimental `qm` backend
([`plugins/qdash-qm`](../plugins/qdash-qm/README.md)), which runs native QUA programs on a
Quantum Machines cluster described by a QuAM state. It follows the emulator overlays: it pulls
`qdash-qm-api` and `qdash-qm-worker` under the same `QDASH_VERSION` tag, makes `qm` the default
backend, and carries its `app/plugins.yaml` inline, with the backend on the `qm-pool` work pool
of the `qm-worker` service (Python 3.12, `linux/amd64` and `linux/arm64`). That inline file
replaces `./config.d` as the configuration override directory here too.

The worker needs three settings, which the overlay refuses to start without. Set them in `.env`
or the environment:

| Variable | Meaning |
| --- | --- |
| `QM_HOST` | Address of the Quantum Machines Manager (QOP server) the worker can reach. |
| `QM_CLUSTER_NAME` | Cluster on that QOP server. |
| `QM_STATE_DIR` | Host directory with the QuAM `state.json` and `wiring.json`, mounted read-only at `/quam_state`. |

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.qm.yaml
docker compose -f compose.yaml -f compose.qm.yaml up -d
```

The published worker has qm-qua and QuAM but not quam-builder, which is not on PyPI. A state
built with quam-builder (`FixedFrequencyQuam`, `FluxTunableQuam`) needs a worker built with it,
under the name the overlay pulls, as the plugin's README describes. To change other backend
options, such as `qubit_map`, `quam_root_class`, or the timeouts, edit the `qm-plugins` config
in the overlay.

## Mount Your Configuration

The images include the default QDash configuration. Operators supply the rest:

- **qubex configuration.** Place the qubex-config checkout at `./data/plugins/qubex`, or set
  `QUBEX_CONFIG_PATH` (the legacy `CONFIG_PATH` still works). The `api` and `user-flow-worker`
  services mount it at `/app/config/qubex-config` and read it only there.
- **Qubex workflow settings.** Set `seed_import`, `params_updater`, and `github` under `config:`
  in `./config.d/plugins/qubex.yaml`. A `./config.d/app/workflow.yaml` still works, but
  `qdash server config validate` reports it as deprecated, and `plugins/qubex.yaml` wins over it.
- **Custom calibration tasks.** Put the tasks in `./plugins/calibtasks/<backend>/`, such as
  `./plugins/calibtasks/qubex/check_lab_rabi.py`. Uncomment the `./plugins/calibtasks` mount in
  `api` and `user-flow-worker`, and set `CALIB_TASKS_EXTRA_PATHS=/app/plugins/calibtasks` in
  `.env`. Both services add these tasks to the built-in ones; a task with a built-in task's name
  replaces it. List the task in `config.d/app/plugins.yaml` to enable it.
- **Replacing the built-in tasks (legacy).** Uncomment the `./calibtasks` mount and the
  `CALIB_TASKS_PATH` setting in `api`. Because this directory replaces the API's built-in task
  catalog, populate it with a complete task tree for the deployed release. The worker imports its
  tasks from the packages installed in its image and has no such mount; use
  `CALIB_TASKS_EXTRA_PATHS` above when the worker must run custom tasks.
- **Configuration overrides.** Put only the files you change under `./config.d`, at the path
  they have in the image, such as `./config.d/app/settings.yaml`, `./config.d/agent/chat.yaml`, or
  `./config.d/plugins/<plugin id>.yaml`.
  `api`, `user-flow-worker`, and `agent-runtime` mount the directory read-only at
  `/app/config.d` and merge each settings file over the image's file: keys you do not set
  keep their defaults, and lists replace the default list. A file under `domain/topologies/` or
  `app/logging/` replaces the image's file of the same name. The image's `domain/` catalogs and
  logging files are part of the release; override them only when needed. The Caddy files are not
  overridable here: the UI image copies them into `/etc/caddy/`. Set `QDASH_CONFIG_OVERRIDE_DIR`
  in `.env` to use another directory (the legacy `QDASH_CONFIG_OVERRIDE_PATH` still works), and restart the
  services after a change.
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
switch between them without moving data. Switch in a maintenance window, with the running stack
stopped and backed up, as
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/#switch-between-source-and-published-images)
describes. Set `QDASH_WHEEL_VERSION` to a PEP 440 version such as `1.13.0+local` to
override the source wheel version. From the repository root, add
`-f compose.override.yaml` last when you have that file:

```bash
# Published images; leave out --profile agent to run without the Agent
docker compose -f compose.yaml --profile agent pull
docker compose -f compose.yaml --profile agent up -d
# Source build
docker compose -f compose.yaml -f deploy/compose.build.yaml up -d --build
```

`task deploy-image` remains for existing setups. It checks the configuration, then runs this
directory's `compose.yaml` with the repository root as the project directory; `task deploy-local`
runs the source stack.

The published images are `latest` unless `.env` sets `QDASH_VERSION`; set it to the release your
checkout is on, or to `beta` for a `develop` checkout.

Keep `ENV` set in `.env`, as the repository's `.env.example` does: the repository-root
`compose.yaml` and this directory's default to different project names, and the same `ENV` makes each
switch replace the other stack's containers instead of starting a second project. The source stack
runs the Agent without a profile; set `COMPOSE_PROFILES=agent` to keep it with the prebuilt images.
Switching to a checkout older than the image release can fail when the newer
release has already migrated the database.

Earlier releases kept saved flows as files in the checkout, which only the source stack mounts.
Before you first switch to the prebuilt images, or leave the checkout, deploy the new release
from source once (`task deploy-local`), so the API copies those flows into MongoDB. Switch only
after the `import-user-flows-to-mongodb-v1` entry of the `migration_ledger` collection is
`completed` with `stats.files_missing` of 0; the
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/#verify-the-deployment)
guide shows how to read it.

To leave the checkout for a standalone installation, after that step, create one as in
[Start QDash](#start-qdash) and point `MONGO_DATA_PATH`, `POSTGRES_DATA_PATH`, and
`CALIB_DATA_PATH` in its `.env` at the checkout's data directories, keeping the checkout's
`MONGO_VERSION` and database credentials. Stop the checkout's stack first, so the two never use
the same data at once.

## Upgrade

First stop the stack, back up the database directory, and keep a copy of the current
`compose.yaml`:

```bash
docker compose down
cp -a data/mongo "data/mongo.backup-$(date +%Y%m%d)"
cp compose.yaml compose.yaml.previous
```

When `MONGO_DATA_PATH` names another directory, or the installation still has
`mongo_data/data/db/`, back up that one instead. The database files
belong to the container's user, so the copy may need `sudo`.

Then replace `compose.yaml` with the one of the new release, keeping local changes in
`compose.override.yaml`, and check the release's `.env.example` for new settings as the
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/#update-a-prebuilt-installation)
guide shows, without printing `.env` values. Set `QDASH_VERSION` in `.env` to the new release.

Before you restart, move the data of an installation created before the `data/` layout
(`mongo_data/`, `postgres_data/`, `calib_data/`, `qubex-config/`) with `migrate-layout.sh` as
[Start QDash](#start-qdash) describes, and move override files from `./config` to `./config.d`
as described below. Otherwise Compose mounts new, empty directories, and QDash starts without
your data or settings.

Then pull and restart:

```bash
curl -fsSLO https://raw.githubusercontent.com/oqtopus-team/qdash/vX.Y.Z/deploy/compose.yaml
docker compose pull
docker compose up -d --remove-orphans
```

The `api` service applies pending database migrations when it starts, before it accepts
requests, and `user-flow-worker` waits until `api` is healthy. A failed migration stops `api`;
`docker compose logs api` shows the cause. To go back, restore `compose.yaml.previous`, the
previous `QDASH_VERSION`, and the database backup.

Saved flows, including their source, are stored in MongoDB, so backing up the database directory backs
them up too. No volume holds flow files; the worker reads each flow's source from MongoDB before
it runs. Keep `MONGO_VERSION` at the release
that wrote the data; upgrade MongoDB separately.

A release that names the override directory `./config.d` no longer mounts `./config` by
default. Move your override files from `./config` to `./config.d`, or keep them in place with
`QDASH_CONFIG_OVERRIDE_DIR=./config` in `.env`. `UI_PORT` and `QDASH_CONFIG_OVERRIDE_PATH` in an
existing `.env` keep working; rename them to `QDASH_PORT` and `QDASH_CONFIG_OVERRIDE_DIR`, which
win when both are set. An older `.env` also sets `CLIENT_URL=http://localhost:${UI_PORT}`: when you
rename `UI_PORT`, remove that line or point it at `${QDASH_PORT}`; otherwise `CLIENT_URL` loses
its port once `UI_PORT` is gone. `qdash server config validate` warns about the legacy names.

A release that reads `config/app/plugins.yaml` no longer reads `config/app/backend.yaml`.
Rename `./config.d/app/backend.yaml` (`./config/app/backend.yaml` in an older layout) to
`./config.d/app/plugins.yaml`; the services refuse to start
while only the legacy name exists.

A release that names the Agent workspace service `agent-sandbox` replaces `agent-exec` and its
volumes. `docker compose up -d --remove-orphans` stops the old container; remove
the old `agent-exec-workspace` and `agent-exec-socket` volumes when you no longer need their
files.

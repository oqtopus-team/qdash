# Deploy QDash from Prebuilt Images

The files here run QDash from published container images. The host needs only Docker with Compose
v2.24.4 or later: no Git checkout, mise, Python, uv, or `qdash` command. Each release after
v1.12 attaches them to its [GitHub Release](https://github.com/oqtopus-team/qdash/releases) as one
bundle, `qdash-deploy_X.Y.Z.tar.gz`:

| File | Purpose |
| --- | --- |
| `compose.yaml` | The QDash services, all from published images |
| `.env.example` | Settings to copy to `.env`, with `QDASH_VERSION` pinned to the release |
| `compose.qm.yaml`, `compose.qibocal-emulator.yaml`, `compose.tergite-emulator.yaml` | Optional [emulator](#try-an-emulator-plugin-backend) and [Quantum Machines](#connect-a-quantum-machines-cluster) backends |
| `README.md` | This guide |

The bundle leaves out the experimental
[`qdash-laboneq`](https://github.com/oqtopus-team/qdash/blob/develop/plugins/qdash-laboneq/README.md) and
[`qdash-qblox`](https://github.com/oqtopus-team/qdash/blob/develop/plugins/qdash-qblox/README.md) backends on
purpose: they have no published images, so they need a repository checkout that builds them.

In the repository, the base and backend Compose files in `deploy/` are generated from the root `compose.yaml` and
`plugins/qdash-<name>/deploy/compose.yaml` with `mise exec -- ./scripts/generate.sh generate-deploy-bundle`. They stay
[downloadable one by one](#download-single-files) for existing installations while the bundle
replaces them. `deploy/compose.build.yaml`, which builds the images from source, is for checkouts only.

Prebuilt image deployment is a preview in v1.12, for staged evaluation. The standard images omit
the Qubex emulator, which needs a
[source build](https://oqtopus-team.github.io/qdash/user-guide/setup/qubex-emulator/). Until it stabilizes, deploy production and laboratory hardware
installations from a source checkout with `./scripts/deploy.sh` (or `mise run deploy-local` / `mise run deploy`), as
[Setup](https://oqtopus-team.github.io/qdash/user-guide/setup/#run-from-a-source-checkout)
describes.

## Start QDash

Download the bundle of the release you deploy, replacing `X.Y.Z`, and verify its checksum:

```bash
release=X.Y.Z
base="https://github.com/oqtopus-team/qdash/releases/download/v${release}"
curl -fsSLO "${base}/qdash-deploy_${release}.tar.gz"
curl -fsSLO "${base}/qdash-deploy_${release}_checksums.txt"
sha256sum -c "qdash-deploy_${release}_checksums.txt"
```

On a macOS host without `sha256sum`, use `shasum -a 256 -c` instead. Continue only when the check
prints `OK`. Extract the bundle, which creates `qdash-deploy/`, copy the settings, and create the
data directories so Docker does not create them owned by root:

```bash
tar -xzf "qdash-deploy_${release}.tar.gz"
cd qdash-deploy
cp .env.example .env
mkdir -p data/mongo/db data/postgres data/calib data/plugins/qubex config.d
```

For the `develop` build, which has no bundle, [download single files](#download-single-files) instead.
The v1.12 releases have no bundle either, and they use other directories and settings: follow
[the guide of v1.12.2](https://github.com/oqtopus-team/qdash/blob/v1.12.2/deploy/README.md)
instead of this one.

Edit `.env`: replace every `change-me` value. The bundle already sets `QDASH_VERSION` to its release.
`QDASH_PORT` (default `5714`) is the one port browsers open; set `CLIENT_URL` only when they
reach QDash at another address, such as through a tunnel or a reverse proxy.
The example selects `qubex` for real hardware. The standard images omit the Qubex emulator.
If your installation uses `qubex_emulator`, keep that setting and build from a
[source checkout](https://github.com/oqtopus-team/qdash/blob/develop/README.md#deploy-with-docker-compose) before upgrading.

Pull the images and start the stack after preparing the hardware configuration:

```bash
docker compose pull
docker compose up -d
```

Open `CLIENT_URL`, or `http://localhost:<QDASH_PORT>` (by default <http://localhost:5714>), and sign in with
`QDASH_ADMIN_USERNAME` and `QDASH_ADMIN_PASSWORD`.

Data lives under `data/` in this directory by default: `data/mongo/db/`, `data/postgres/`, and
`data/calib/`. To keep `data/` and `config.d/` together under another directory, set
`QDASH_HOME` in `.env` to its absolute path, such as `QDASH_HOME=/srv/qdash`, and create the
directories above there instead. `MONGO_DATA_PATH`, `POSTGRES_DATA_PATH`, `CALIB_DATA_PATH`,
`QUBEX_CONFIG_PATH`, and `QDASH_CONFIG_OVERRIDE_DIR` each win over it for one directory. A
`QDASH_HOME` exported in the shell counts too and wins over `.env`. Setting it moves no data: stop the
stack and move the existing directories first. Do not share the home of a `qdash server start`
instance: native instances manage their own `mongod` (`data/mongo/qdash-mongod.json`), generated
credentials (`config/mongo-credentials.json`), and SQLite Prefect database there. Paths such as
`./config.d` and `data/mongo/db` in this guide are under `QDASH_HOME` when it is set.

An installation created before the `data/` layout keeps its data in `mongo_data/data/db/`,
`postgres_data/`, `calib_data/`, and `qubex-config/`. Unless `.env` sets the variables to those
directories, Compose now mounts the new, empty ones. Move them with the release's
`scripts/migrate-layout.sh`, which needs only bash, with the stack stopped. Give `down` the same `-f`
options you start the stack with:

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
inside the image. The host needs no Python, and `--no-deps` keeps the databases stopped:

```bash
docker compose config --quiet
docker compose run --rm --no-deps api qdash server config validate --external --no-ui
```

[Operations](https://oqtopus-team.github.io/qdash/user-guide/operations/) covers logs, restarts,
stopping, and how to read the commit of a running image.

### Download Single Files

The bundle's files are also in the repository's `deploy/` directory. To run the `develop` build, or a
release after v1.12 without its bundle, set `ref` to `develop` or to the release tag `vX.Y.Z`, and run
in a new directory:

```bash
ref=develop
base="https://raw.githubusercontent.com/oqtopus-team/qdash/${ref}/deploy"
curl -fsSLO "${base}/compose.yaml"
curl -fsSL -o .env "${base}/.env.example"
mkdir -p data/mongo/db data/postgres data/calib data/plugins/qubex config.d
```

These files do not pin a version. Set `QDASH_VERSION` in `.env` to `beta` for the images built from
`develop`, or to the release without its `v`, `X.Y.Z`.

A v1.12 release does not use the directories above: it reads `mongo_data/`, `postgres_data/`,
`calib_data/`, `qubex-config/`, and `config/`, and names the Qubex tree in `CONFIG_PATH`. Install it with
the guide of its own tag, such as [v1.12.2](https://github.com/oqtopus-team/qdash/blob/v1.12.2/deploy/README.md).
Its `deploy/` directory has `compose.yaml`, `.env.example`, and the emulator overlays from v1.12.0, and
`compose.qm.yaml` from v1.12.1.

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

## Optional Remote MCP with Cloudflare Managed OAuth

Keep the existing HTTPS origin, DNS, Tunnel, published port and Caddy routes. The Agent
Runtime serves both the existing bearer endpoint at `/mcp` and the OAuth endpoint at `/mcp/<project-id>`. Users need a browser and an OAuth-capable MCP client.
They do not install QDash or configure API tokens or Cloudflare service credentials.

1. Keep the web Access application and its policies. In the same Cloudflare account, create
   a second self-hosted application for **only** `<existing-host>/mcp/*`. Explicitly attach
   the existing user Allow policy. More specific [Access paths](https://developers.cloudflare.com/cloudflare-one/access-controls/policies/app-paths/)
   do not inherit the parent policy. Enable [Managed OAuth](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/)
   and localhost and loopback callbacks for Codex on this application. Preserve the Host and
   signed assertion headers. Keep the API private and allow it to fetch the issuer's signing keys.
2. Keep the existing `ENV` and `CLIENT_URL` (an HTTPS origin such as `https://lab.example.org`).
   Include `agent` in the existing `COMPOSE_PROFILES`. Add three public identifiers to the
   same `.env` for each instance. Use distinct web and MCP applications for each instance.

   ```dotenv
   QDASH_CF_ISSUER=https://your-team.cloudflareaccess.com
   QDASH_CF_WEB_AUD=<web-application-audience>
   QDASH_CF_MCP_AUD=<mcp-application-audience>
   ```

3. Run the usual `mise run deploy` from a checkout, or `docker compose up -d` with matching
   published images. No extra Compose file is needed.
4. Before rollout, check that unauthenticated requests to `/mcp/<project-id>` receive an OAuth
   challenge (401 with discovery metadata), that discovery succeeds and that a current service
   client can still use the exact `/mcp` path. In **Settings → Agent Integration**, link the
   signed-in account, copy the command and approve Codex in the browser with a regular member's
   email. Check a chip read, project denial and revocation. Never log assertions or tokens.

The API links a verified web issuer and subject to one QDash user. Each delegated request verifies
the MCP audience, link, account and project access. The client cannot override the project with
a header. Both paths use the same tool policy and QDash permissions. Forum posts and calibration
runs require an explicit approval form for each call. Keep `QDASH_MCP_READ_ONLY=1` and
`QDASH_MCP_FEEDBACK=0` in the Agent Runtime environment to restrict both paths to reads.
Both routes report tool usage by default. Set `QDASH_MCP_TELEMETRY=0` in the Agent Runtime
environment to disable reporting for both. To disable OAuth,
unset the three identifiers and redeploy, then remove the path application. Existing links remain
stored until disconnected.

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

The bundle has both overlays next to `compose.yaml`. If you
[downloaded single files](#download-single-files), download one overlay from the same `ref` too:

```bash
curl -fsSLO "https://raw.githubusercontent.com/oqtopus-team/qdash/${ref}/deploy/compose.qibocal-emulator.yaml"
```

`QDASH_VERSION` in `.env` tags the overlay's images too. Start the stack with one overlay:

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

Each file is a generated, identical copy of `plugins/qdash-<name>/deploy/compose.yaml`, which a
checkout runs from the repository root. To build the rest of the stack from source, put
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
([`plugins/qdash-qm`](https://github.com/oqtopus-team/qdash/blob/develop/plugins/qdash-qm/README.md)), which runs native QUA programs on a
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

The bundle has the overlay. If you [downloaded single files](#download-single-files), download
`compose.qm.yaml` from the same `ref` first. Then start the stack:

```bash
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

To check the configuration before starting published images with this directory's `compose.yaml`
and the repository root as the project directory, run
`python3 scripts/check_deploy_config.py --prebuilt && docker compose --project-directory . -f deploy/compose.yaml up -d`;
`mise run deploy-local` (or `./scripts/deploy.sh`) runs the source stack.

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
from source once (`./scripts/deploy.sh` or `mise run deploy-local`), so the API copies those flows into MongoDB. Switch only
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

An upgrade replaces the bundle's files and keeps yours: `.env`, `compose.override.yaml`,
`config.d/`, and `data/`. Keep `ENV` in `.env` unchanged too: it names the Compose project, so
another value starts a second project with new, empty volumes for the Agent's state.

Every command must name the Compose files the stack was started with, in the same order. Without the
overlay, `up -d --remove-orphans` removes the backend's worker, such as `qm-worker`, and runs the
standard `api` image; without `compose.override.yaml`, it drops your local changes. In the
installation directory, define `stack` once for the commands below. Without a backend overlay, or with
every file listed in `COMPOSE_FILE` in `.env`, Compose finds the files itself:

```bash
stack() { docker compose "$@"; }
```

With an overlay passed as `-f`, name the same files, `compose.override.yaml` last, or leave it out
when you have none. Compose does not load it by itself once you pass `-f`:

```bash
stack() { docker compose -f compose.yaml -f compose.qm.yaml -f compose.override.yaml "$@"; }
```

Add the `--profile` options you use, unless `COMPOSE_PROFILES` in `.env` sets them.
`stack config --services` must list every service you run, the backend's worker included. To need no `-f` at all,
set `COMPOSE_FILE=compose.yaml:compose.qm.yaml:compose.override.yaml` in `.env` instead.

Stop the stack, back up the database directory, and keep copies of `.env` and the Compose files.
`mongo_data` is the host directory the stack mounts, wherever `MONGO_DATA_PATH` or `QDASH_HOME`
places it (`sed` also turns the `$$` that Compose prints for a literal `$` back into `$`). Continue only when `ls` lists its `WiredTiger` file:

```bash
stack config --services
mongo_data="$(stack config | grep -B1 'target: /data/db$' | sed -n 's/^ *source: //p' | sed 's:/*$::; s:\$\$:$:g')"
: "${mongo_data:?Cannot determine MongoDB data directory}"
echo "$mongo_data"
ls "$mongo_data/WiredTiger"
stack down
cp -a "$mongo_data" "$mongo_data.backup-$(date +%Y%m%d)"
mkdir -p previous && cp -p .env compose*.yaml previous/
```

The database files belong to the container's user, so `ls` and the copy may need `sudo`. When
`QDASH_HOME` is set, `config.d/` and the other data directories are there too, not in this directory.

Then download and verify the new release's bundle and extract it over the installation. The bundle
replaces `compose.yaml` and every backend overlay, so repeat an edit you made in one, such as
`compose.qm.yaml`, from its copy in `previous/`. Other local changes belong in `compose.override.yaml`:

```bash
release=X.Y.Z
base="https://github.com/oqtopus-team/qdash/releases/download/v${release}"
curl -fsSLO "${base}/qdash-deploy_${release}.tar.gz"
curl -fsSLO "${base}/qdash-deploy_${release}_checksums.txt"
sha256sum -c "qdash-deploy_${release}_checksums.txt" &&
  tar -xzf "qdash-deploy_${release}.tar.gz" --strip-components=1
```

This also moves an installation of [single files](#download-single-files) to the bundle.

Set `QDASH_VERSION` in `.env` to the new release: the bundle pins it only in `.env.example`. Check
`.env.example` for new settings as the
[System Updates](https://oqtopus-team.github.io/qdash/user-guide/system-updates/#update-a-prebuilt-installation)
guide shows, without printing `.env` values.

Before you restart, move the data of an installation created before the `data/` layout
(`mongo_data/`, `postgres_data/`, `calib_data/`, `qubex-config/`) with `migrate-layout.sh` as
[Start QDash](#start-qdash) describes, and move override files from `./config` to `./config.d`
as described below. Otherwise Compose mounts new, empty directories, and QDash starts without
your data or settings.

Then pull and restart:

```bash
stack pull
stack up -d --remove-orphans
```

The `api` service applies pending database migrations when it starts, before it accepts
requests, and `user-flow-worker` waits until `api` is healthy. A failed migration stops `api`;
`stack logs api` shows the cause.

To go back, restore the previous settings, Compose files, and database backup, and start the same
files again with `stack`, defined as above. Read `mongo_data` again after restoring the settings, and
check that its backup is next to it:

```bash
stack down
cp -p previous/.env previous/compose*.yaml .
mongo_data="$(stack config | grep -B1 'target: /data/db$' | sed -n 's/^ *source: //p' | sed 's:/*$::; s:\$\$:$:g')"
: "${mongo_data:?Cannot determine MongoDB data directory}"
ls -d "$mongo_data.backup-YYYYMMDD"
mv "$mongo_data" "$mongo_data.failed"
cp -a "$mongo_data.backup-YYYYMMDD" "$mongo_data"
stack pull
stack up -d --remove-orphans
```

If you moved the data to the `data/` layout during the upgrade, the previous `compose.yaml` and `.env`
name the earlier directories: put the database backup, and the other directories you moved, back there
before `stack up`.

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

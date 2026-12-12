# qdash-cli

`qdash` sets up and operates a QDash installation that runs from prebuilt images with Docker Compose. It writes `compose.yaml` and a `.env` with generated passwords, checks the host, starts and stops the stack, backs up MongoDB, and upgrades to a new image tag. It is built on Typer, Pydantic, and Rich.

## Install

The installer installs [uv](https://docs.astral.sh/uv/) when it is missing, then installs the CLI from PyPI as a uv tool:

```sh
curl -LsSf https://raw.githubusercontent.com/oqtopus-team/qdash/main/cli/install.sh | sh
```

The installer reads two environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `QDASH_CLI_SOURCE` | `qdash-cli` | What `uv tool install` installs: a PyPI name, a local path such as `./cli`, or a Git URL such as `git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli` |
| `QDASH_CLI_VERSION` | unset | A version to pin when the source is a PyPI name, such as `0.1.0` |

With uv already installed, install the CLI, or run it once without installing. The package installs two equivalent commands, `qdash` and `qdash-cli`:

```sh
uv tool install qdash-cli
uvx qdash-cli --help             # or: uvx --from qdash-cli qdash --help
```

To try the build of the `develop` branch, run its images, which carry the `beta` tag; `init` then writes the `develop` branch's `deploy/compose.yaml`:

```sh
qdash init --local --qdash-version beta ~/qdash
```

From a repository checkout, run `uvx --from ./cli qdash --help`.

## Quick start

```sh
qdash init --local ~/qdash   # qubex_emulator backend, first free port from 5714, generated passwords
qdash doctor ~/qdash
qdash up ~/qdash
```

`init` prints the administrator password once; it is also stored in `.env`. Open `http://localhost:5714` (or the port `init` reports) and sign in.

## Commands

Every command takes the installation directory as `DIR` (default: the current directory). `qdash logs` takes it as `--dir`, because its positional argument is the service.

| Command | Purpose |
| --- | --- |
| `qdash init [DIR]` | Write `compose.yaml` and `.env` (mode 600) and create data directories (`--from REPO_DIR` takes over a source checkout) |
| `qdash doctor [DIR]` | Validate Docker, Docker Compose, files, `.env` settings, and configuration overrides (`--strict` fails on warnings) |
| `qdash up [DIR]` | Start services with `docker compose up -d` and wait for `/api/health` |
| `qdash down [DIR]` | Stop services with `docker compose down` (`--volumes` removes named volumes, keeping bind-mounted data) |
| `qdash status [DIR]` | Show container status (`docker compose ps`; `--json` outputs service, state, health, and ports) |
| `qdash ls` | List QDash installations on this host (`--json` outputs an array; alias: `qdash list`) |
| `qdash logs [SERVICE]` | Stream `docker compose logs` (`-f`/`--follow`, `--tail N`, `--dir DIR`; no `--json`) |
| `qdash backup [DIR]` | Copy `.env` and `compose.yaml` and write a compressed MongoDB archive |
| `qdash upgrade [DIR] [--to VERSION]` | Back up, update `QDASH_VERSION` and `compose.yaml`, pull, restart, and wait for the API |
| `qdash self-update` | Update `qdash-cli` via `uv tool upgrade` (`--version`, `--check`, `--dry-run`) |

### Command details

- **`init`**: Prompts interactively unless `--local`, `--yes`, `--non-interactive`, `--json`, or
  `--dry-run` is passed (`--dry-run` previews files, directories, port, and kept settings without
  writing or generating passwords). Supports `--name`/`--env`, `--backend qubex|qubex_emulator`,
  `--port`, `--client-url`, `--qdash-version`, repeatable `--profile agent|tunnel`, and `--force`.
  Without `--qdash-version`, `init` pins `QDASH_VERSION` to the latest QDash release on GitHub,
  or writes `latest` with a warning when GitHub is unreachable; a leading `v`, as in `v1.12.0`, is
  dropped. It writes that release's `deploy/compose.yaml` from GitHub as `compose.yaml`, and this
  CLI's bundled copy with a warning when the file cannot be fetched.
  With `--force`, if existing database directories (`MONGO_DATA_PATH` / `POSTGRES_DATA_PATH`,
  default `./mongo_data/data/db` and `./postgres_data`) already hold data, `init` preserves those
  paths, `MONGO_VERSION`, database credentials, and the administrator password (with original
  quoting) so existing data stays readable. `init` also creates `config/`, the configuration
  override directory; see [Configuration overrides](#configuration-overrides).
  `--from REPO_DIR` takes its settings from a source checkout instead; see
  [Move from a source checkout](#move-from-a-source-checkout).
- **`doctor`**: Checks for a unique valid `ENV`, remaining `change-me` values, `MONGO_VERSION`,
  `UI_PORT` conflicts, `TUNNEL_TOKEN` (when `tunnel` is enabled), AI credentials (when `agent` is
  enabled), and `CONFIG_PATH` (for `qubex`). It also parses every YAML file in the configuration
  override directory: invalid YAML, a settings file such as `app/settings.yaml` whose root is not a
  mapping, and a legacy `app/backend.yaml` without `app/plugins.yaml` fail; a missing directory and
  a `COPILOT_CONFIG_PATH` in `.env` warn.
- **`up`**: Waits until `/api/health` responds on `UI_PORT` (after database migrations finish),
  defaulting to `--timeout 600` (skip with `--no-wait`). Prints API logs and hints on failure or
  timeout.
- **`backup`**: Writes `DIR/backups/YYYYMMDD-HHMMSS/mongo.archive.gz` (`--out PARENT`,
  `--dry-run`); requires `mongo` to be running. Stops `api` and `user-flow-worker` during the dump
  and restarts them afterward—even if the dump fails—unless `--no-stop-writers` is set. Fails
  before dumping if running services cannot be listed, and reports the saved backup path plus the
  `docker compose -p ENV start ...` recovery command if a writer fails to restart.
- **`upgrade`**: Without `--to`, targets the latest GitHub release and prompts unless `--yes` or
  `--non-interactive` is passed; a leading `v` in `--to`, as in `v1.12.0`, is dropped. Supports
  `--skip-backup`, `--dry-run`, `--no-wait`, `--timeout`, `--allow-downgrade`,
  `--use-bundled-compose`, and `--force`. Prints rollback steps on failure (stopping API and worker
  before restoring MongoDB), never modifies `MONGO_VERSION` (upgrade MongoDB separately), and
  refuses to run if the shell exports a conflicting `QDASH_VERSION` or `DIR` is a QDash source
  checkout (update a checkout with `git pull` and `task deploy`, or move it with `init --from`).
  `upgrade` fetches the target release's `deploy/compose.yaml` from GitHub (the `vX.Y.Z` tag;
  `develop` for `beta` and `main` for `latest`), so the CLI does not need a `self-update` before
  each application upgrade. When that file cannot be fetched for another version, or for a moving
  tag, `upgrade` stops before changing anything; `--use-bundled-compose` continues with this CLI's
  bundled copy and a warning. When `compose.yaml` differs from the target's, `upgrade` replaces it
  (the backup keeps the old copy, and a failed pull restores it); keep local Compose changes in
  `compose.override.yaml`, which Docker Compose reads next to `compose.yaml`. It also creates the
  configuration override directory when it is missing. When both versions are releases, `upgrade`
  refuses a target older than `QDASH_VERSION`, because database migrations are not reversed,
  unless `--allow-downgrade` is passed. When the target is the current version and `compose.yaml`
  already matches the release's file, or that file cannot be fetched, `upgrade` reports that the
  installation is up to date and changes nothing; `--force` pulls and restarts anyway.
- **`self-update`**: Prints manual instructions when `uv` is not on `PATH`.

Every `docker compose` command runs with `-p` set to `ENV` from `.env`, so a `COMPOSE_PROJECT_NAME` or `ENV` exported in the shell cannot point it at another installation.

Exit status is 0 on success, 1 when a command or check fails, and 2 on a usage error. `up`, `down`, `status`, and `logs` exit with the status of the `docker compose` command they run when it fails, and `upgrade` does the same when `docker compose up` fails.

## Configuration overrides

The images include QDash's default configuration. To change part of it, put only the files you
change in `DIR/config/`, at the path they have under `config/` in the repository, such as
`config/app/settings.yaml` or `config/agent/chat.yaml`. The services merge each settings file over
the bundled one, so keys you leave out keep their defaults; a file under `domain/topologies/` or
`app/logging/` replaces the bundled file of the same name. Set `QDASH_CONFIG_OVERRIDE_PATH` in
`.env` to use another directory. Restart the stack after a change, and run `qdash doctor` to
check the files.

## Move from a source checkout

`qdash init --from REPO_DIR` moves an installation started from a repository checkout with
`docker compose up` to prebuilt images, without moving its data:

```sh
qdash init --from ~/src/qdash ~/qdash
(cd ~/src/qdash && docker compose down)
qdash doctor ~/qdash
qdash up ~/qdash
```

`init --from` reads `REPO_DIR/.env` and writes a new `.env` that keeps:

- `ENV`, `UI_PORT`, `CLIENT_URL`, `DEFAULT_BACKEND`, and `COMPOSE_PROFILES`, unless `--name`,
  `--port`, `--client-url`, `--backend`, or `--profile` is passed. The same `ENV` keeps the named
  volumes, such as the Agent's conversations.
- `MONGO_VERSION`, the database accounts and passwords, the administrator account, and every other
  non-empty setting, such as `TUNNEL_TOKEN` and `GITHUB_TOKEN`. The database accounts default to
  the repository `compose.yaml`'s defaults when the checkout's `.env` leaves them unset.
- `MONGO_DATA_PATH`, `POSTGRES_DATA_PATH`, `CALIB_DATA_PATH`, and `CONFIG_PATH` as absolute paths
  into the checkout, so the new installation uses the same data in place.

It copies the files the checkout added or changed under `config/` (found with `git status`;
`config/caddy/` and `config/qubex-config/` are skipped) and the files of the checkout's
`config.local/` into `DIR/config/`. Without git, it warns and leaves that copy to you.
`--from` never prompts, and `--dry-run` shows the plan.

To switch back, run `qdash down DIR` and then `docker compose up -d --build` in the checkout. Both
stacks use the same data, but a checkout older than the image release may not read a database
that the newer release has migrated.

## Automation and agents

Every command except `logs` takes `--json`. Standard output then carries exactly one JSON document, the command's result, and nothing else: progress lines, tables, `docker compose` output, and the update notice go to standard error or are dropped. A failure prints `{"error": "...", "exit_code": 1, "warnings": [...]}` to standard error, with any warnings raised before it; a success that warned prints `{"warnings": [...]}` there instead. The exit status follows the rules above. The output of `docker compose` and `uv` also goes to standard error and comes before that document, so a command that ran them can have more than JSON there; the document is always the last thing written. `init --json` never prints the administrator password; `admin_password_stored_in` names the `.env` that holds it.

No command waits on standard input under `--json`, `--non-interactive`, `--yes`, or when standard input or output is not a terminal. Commands that would ask (`init`, and `upgrade` without `--to`) use their defaults and flags instead.

```sh
qdash init --local --dry-run --json /srv/qdash      # the plan, nothing written
qdash init --local --non-interactive --json /srv/qdash
qdash doctor --json /srv/qdash
qdash upgrade --non-interactive --json /srv/qdash   # latest release, no question
qdash status --json /srv/qdash
```

## Updates

After a command on a terminal, `qdash` prints one line to standard error when PyPI has a newer qdash-cli, and `qdash self-update` installs it. The check runs at most once a day; its answer is cached in `$XDG_CACHE_HOME/qdash/update-check.json` (default `~/.cache/qdash`), and a failed lookup never fails the command. A stable release is only offered newer stable releases; a pre-release such as `0.1.0b1` is also offered newer pre-releases. The check is skipped with `--json`, without a terminal, when `CI` is set, and when `QDASH_NO_UPDATE_CHECK` is `1`, `true`, or `yes`.

## Multiple instances on one server

Each installation is a directory with its own `compose.yaml`, `.env`, and data directories. Two installations can run side by side when they differ in two settings in `.env`:

- `ENV`, the Compose project name. Containers, volumes, and networks are prefixed with it.
- `UI_PORT`, the only port published on the host.

`qdash init` chooses both: `ENV` comes from the directory name (or `--name`), and `UI_PORT` is the first free port from 5714. It refuses an `ENV` that another directory already uses.

```sh
qdash init --local ~/qdash/lab-a          # ENV=lab-a, UI_PORT=5714
qdash init --local ~/qdash/lab-b          # ENV=lab-b, UI_PORT=5715 while lab-a holds 5714
qdash init --name staging --port 8080 /srv/qdash
qdash ls
```

`qdash doctor` fails when another directory registered the same `ENV`, or when another process listens on `UI_PORT`. A port held by this installation's own running stack passes.

## Development

The CLI is a standalone uv project with its own environment (Typer, Pydantic, Rich, PyYAML, packaging) and lockfile, `cli/uv.lock`. It is not a member of the repository's uv workspace: a member would install its `qdash` script over the one from `qdash-sdk`. The repository-root `ty` run excludes `cli/`; Ruff uses the repository-root configuration. From the repository root:

```sh
task ci-cli                  # ty, pytest, and `sh -n cli/install.sh`; part of `task check`
uv run ruff check cli && uv run ruff format --check cli
uv run --project cli --frozen ty check cli/src cli/tests
uv run --project cli --frozen pytest cli/tests
uvx --no-cache --from ./cli qdash --help
```

`--frozen` uses `cli/uv.lock` as committed. After changing dependencies in `cli/pyproject.toml`, run `uv lock --project cli` and commit the lockfile. Without `--no-cache`, `uvx` may reuse an earlier build of the same version.

### Release

`qdash-cli` versions independently of QDash releases. It takes its version from Git with `hatch-vcs`: a `cli-vX.Y.Z` tag releases it as `X.Y.Z`, and a build outside a tagged checkout without metadata reports `0.0.0`. QDash `vX.Y.Z` tags do not release the CLI. Pushing a `cli-vX.Y.Z` tag runs `publish-qdash-cli.yml`, which tests, lints, and builds the package, installs the built wheel to check `qdash --version`, and publishes it to PyPI. Pull requests that change `cli/`, `deploy/compose.yaml`, or `deploy/.env.example` run the same checks without publishing. To check a build locally:

```sh
SETUPTOOLS_SCM_PRETEND_VERSION=0.1.0b1 uv build --project cli --out-dir /tmp/qdash-cli-dist
```

The package has four layers; each imports only the layers listed before it:

| Package | Contents |
| --- | --- |
| `qdash_cli.domain` | Enums, Pydantic options and results, the `.env` parser, and errors. No I/O. |
| `qdash_cli.infra` | Subprocesses, Docker Compose queries, HTTP lookups (PyPI, GitHub Releases), the update-check cache, the installation directory, bundled templates, and `RuntimeContext`. |
| `qdash_cli.usecases` | One `run_*` function per command: typed options in, a typed result out, no terminal output. |
| `qdash_cli.cli` | The Typer app, Rich prompts (`prompts.py`, never imported by use cases), and Rich rendering, including `--json`. |

`compose.yaml` and `env.example` in `src/qdash_cli/templates/` are copies of `deploy/compose.yaml` and `deploy/.env.example`. After changing either, run `uv run python cli/scripts/sync_templates.py`; a test fails while they differ.

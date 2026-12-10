# qdash-cli

`qdash` sets up and operates a QDash installation that runs from prebuilt images with Docker Compose. It writes `compose.yaml` and a `.env` with generated passwords, checks the host, starts and stops the stack, backs up MongoDB, and upgrades to a new image tag. It is built on Typer, Pydantic, and Rich.

> [!WARNING]
> **Under construction.** Prebuilt QDash images and PyPI packages for `qdash-cli` are not published yet; see `deploy/README.md`. Until they are, `qdash up` cannot pull the `qdash-*` images, and the CLI should be installed from a checkout or Git URL.

## Install

The installer installs [uv](https://docs.astral.sh/uv/) when it is missing, then installs the CLI as a uv tool:

```sh
curl -LsSf https://raw.githubusercontent.com/oqtopus-team/qdash/develop/cli/install.sh | sh
```

The installer reads two environment variables:

| Variable | Default | Meaning |
| --- | --- | --- |
| `QDASH_CLI_SOURCE` | `qdash-cli` | What `uv tool install` installs: a PyPI name, a local path such as `./cli`, or a Git URL such as `git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli` |
| `QDASH_CLI_VERSION` | unset | A version to pin when the source is a PyPI name, such as `0.1.0` |

With uv already installed, install or run the CLI directly:

```sh
uv tool install --upgrade "git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli"
uvx --from "git+https://github.com/oqtopus-team/qdash.git#subdirectory=cli" qdash --help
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

| Command | What it does |
| --- | --- |
| `qdash init [DIR]` | Writes `compose.yaml` and `.env` (mode 600) and creates the data directories. Asks for each setting on a terminal unless `--local`, `--yes`, `--non-interactive`, `--json`, or `--dry-run` is given. `--dry-run` shows the plan (files, directories, port, kept settings) without writing anything or generating passwords. Options: `--name`/`--env` for the Compose project name, `--backend qubex\|qubex_emulator`, `--port`, `--client-url`, `--qdash-version`, `--profile agent\|tunnel` (repeatable), `--force` to overwrite existing files. With `--force`, when a database directory named by the existing `.env` (`MONGO_DATA_PATH` and `POSTGRES_DATA_PATH`, default `./mongo_data/data/db` and `./postgres_data`, relative to `DIR`) already holds data, it keeps those paths, `MONGO_VERSION`, the database accounts and passwords, and the administrator password from the existing `.env`, with their original quoting, so the data stays readable. |
| `qdash doctor [DIR]` | Checks Docker, Docker Compose, the files, and `.env`: a valid `ENV` that no other installation uses, leftover `change-me` values, `MONGO_VERSION`, `UI_PORT` and who listens on it, `TUNNEL_TOKEN` for the `tunnel` profile, an AI key or endpoint for the `agent` profile, and `CONFIG_PATH` for the `qubex` backend. `--strict` fails on warnings too. |
| `qdash up [DIR]` | Runs `docker compose up -d` and waits until `/api/health` answers on the port Caddy publishes (`UI_PORT`). The API answers only after database migrations finish. When `up -d` fails or the wait times out, it prints the API log and hints. `--no-wait`, `--timeout SECONDS` (default 600). |
| `qdash down [DIR]` | Runs `docker compose down`; `--volumes` also removes named volumes. The bind-mounted data directories stay. |
| `qdash status [DIR]` | Runs `docker compose ps`; with `--json`, prints each container's service, state, health, and published ports. |
| `qdash ls` | Lists the QDash installations on this host with their status, image tag, backend, port, and directory; `--json` prints a JSON array. Alias: `qdash list`. |
| `qdash logs [SERVICE]` | Runs `docker compose logs`; `-f`/`--follow`, `--tail N`, `--dir DIR`. It streams for people and has no `--json`. |
| `qdash backup [DIR]` | Copies `.env` and `compose.yaml` and writes `mongodump --archive --gzip` to `DIR/backups/YYYYMMDD-HHMMSS/mongo.archive.gz`. The mongo service must be running. By default it stops the running `api` and `user-flow-worker` for the dump and starts them again afterwards, also when the dump fails; `--no-stop-writers` keeps them running. It fails without dumping when it cannot list the running services, and fails after the dump, naming the saved backup and the `docker compose -p ENV start ...` command to run, when a writer does not start again. `--out PARENT`, `--dry-run`. |
| `qdash upgrade [DIR] [--to VERSION]` | Without `--to`, targets the latest QDash release on GitHub and, on a terminal, asks before upgrading (`--yes` or `--non-interactive` skip the question). Backs up, sets `QDASH_VERSION`, runs `docker compose pull` and `up -d`, and waits for the API. On failure it prints rollback steps, which stop the API and worker before restoring MongoDB. It never changes `MONGO_VERSION`; upgrade MongoDB separately. It refuses to run while the shell exports a different `QDASH_VERSION`, which Compose would prefer to `.env`. `--skip-backup`, `--dry-run`, `--no-wait`, `--timeout`. |
| `qdash self-update` | Updates qdash-cli itself with `uv tool upgrade qdash-cli`, or installs one release with `--version VERSION`. `--check` only reports whether PyPI has a newer release; `--dry-run` prints the `uv` command. Without uv on `PATH` it prints the manual steps instead. |

Every `docker compose` command runs with `-p` set to `ENV` from `.env`, so a `COMPOSE_PROJECT_NAME` or `ENV` exported in the shell cannot point it at another installation.

Exit status is 0 on success, 1 when a command or check fails, and 2 on a usage error. `up`, `down`, `status`, and `logs` exit with the status of the `docker compose` command they run when it fails, and `upgrade` does the same when `docker compose up` fails.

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

The CLI is a standalone uv project with its own environment (Typer, Pydantic, Rich, packaging) and lockfile, `cli/uv.lock`. It is not a member of the repository's uv workspace: a member would install its `qdash` script over the one from `qdash-sdk`. The repository-root `ty` run excludes `cli/`; Ruff uses the repository-root configuration. From the repository root:

```sh
task ci-cli                  # ty, pytest, and `sh -n cli/install.sh`; part of `task check`
uv run ruff check cli && uv run ruff format --check cli
uv run --project cli --frozen ty check cli/src cli/tests
uv run --project cli --frozen pytest cli/tests
uvx --no-cache --from ./cli qdash --help
```

`--frozen` uses `cli/uv.lock` as committed. After changing dependencies in `cli/pyproject.toml`, run `uv lock --project cli` and commit the lockfile. Without `--no-cache`, `uvx` may reuse an earlier build of the same version.

### Release

`qdash-cli` takes its version from Git with `hatch-vcs`, like `qdash-client` and `qdash-sdk`: a `vX.Y.Z` tag releases it as `X.Y.Z`, and a build outside a tagged checkout without metadata reports `0.0.0`. The `publish-qdash-client.yml` workflow builds and tests it with the other two Python packages and publishes it to PyPI after `qdash-sdk`, at the same version. Changes under `cli/` trigger that release pipeline. To check a build locally:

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

# qdash-cli

`qdash` sets up and operates a QDash installation that runs from prebuilt images with Docker Compose. It writes `compose.yaml` and a `.env` with generated passwords, checks the host, starts and stops the stack, backs up MongoDB, and upgrades to a new image tag. It uses only the Python standard library.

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
qdash init --local ~/qdash   # fake backend, first free port from 5714, generated passwords
qdash doctor ~/qdash
qdash up ~/qdash
```

`init` prints the administrator password once; it is also stored in `.env`. Open `http://localhost:5714` (or the port `init` reports) and sign in.

## Commands

Every command takes the installation directory as `DIR` (default: the current directory). `qdash logs` takes it as `--dir`, because its positional argument is the service.

| Command | What it does |
| --- | --- |
| `qdash init [DIR]` | Writes `compose.yaml` and `.env` (mode 600) and creates the data directories. Asks for each setting on a terminal unless `--local` or `--yes` is given. Options: `--name`/`--env` for the Compose project name, `--backend fake\|qubex`, `--port`, `--client-url`, `--qdash-version`, `--profile agent\|tunnel` (repeatable), `--force` to overwrite existing files. |
| `qdash doctor [DIR]` | Checks Docker, Docker Compose, the files, and `.env`: a valid `ENV` that no other installation uses, leftover `change-me` values, `MONGO_VERSION`, `UI_PORT` and who listens on it, `TUNNEL_TOKEN` for the `tunnel` profile, an AI key or endpoint for the `agent` profile, and `CONFIG_PATH` for the `qubex` backend. `--json` prints JSON; `--strict` fails on warnings too. |
| `qdash up [DIR]` | Runs `docker compose up -d` and waits until `http://localhost:UI_PORT/api/health` answers. The API answers only after database migrations finish. On a timeout it prints the API log and hints. `--no-wait`, `--timeout SECONDS` (default 600). |
| `qdash down [DIR]` | Runs `docker compose down`; `--volumes` also removes named volumes. The bind-mounted data directories stay. |
| `qdash status [DIR]` | Runs `docker compose ps`. |
| `qdash ls` | Lists the QDash installations on this host with their status, image tag, backend, port, and directory; `--json` prints JSON. Alias: `qdash list`. |
| `qdash logs [SERVICE]` | Runs `docker compose logs`; `-f`/`--follow`, `--tail N`, `--dir DIR`. |
| `qdash backup [DIR]` | Copies `.env` and `compose.yaml` and writes `mongodump --archive --gzip` to `DIR/backups/YYYYMMDD-HHMMSS/mongo.archive.gz`. The mongo service must be running. `--out PARENT`, `--dry-run`. |
| `qdash upgrade [DIR] --to VERSION` | Backs up, sets `QDASH_VERSION`, runs `docker compose pull` and `up -d`, and waits for the API. On failure it prints rollback steps. It never changes `MONGO_VERSION`; upgrade MongoDB separately. `--skip-backup`, `--dry-run`, `--no-wait`, `--timeout`. |

Exit status is 0 on success, 1 when a command or check fails, and 2 on a usage error. `up`, `down`, `status`, and `logs` exit with the status of the `docker compose` command they run when it fails, and `upgrade` does the same when `docker compose up` fails.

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

The CLI is a standalone uv project, not a member of the repository's uv workspace: a member would install its `qdash` script over the one from `qdash-sdk`. Ruff and ty use the repository-root configuration. From the repository root:

```sh
uv run ruff check cli && uv run ruff format --check cli
uv run ty check cli/src cli/tests
uv run pytest cli/tests
```

`compose.yaml` and `env.example` in `src/qdash_cli/templates/` are copies of `deploy/compose.yaml` and `deploy/.env.example`. After changing either, run `uv run python cli/scripts/sync_templates.py`; a test fails while they differ.

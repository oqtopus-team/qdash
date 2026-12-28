---
name: dev-verify
description: >
  Verify a QDash change against a running local instance. Use after changing the API, the UI, the
  workflow, or the runtime, when a unit test cannot show that the change works: start a disposable
  emulator instance with demo data, call the API or open the pages, read the service logs, and stop
  it. Do not use for hardware, a persistent Lab instance, or a deployed server.
---

# Verify a Change on a Local Instance

Each instance has its own ports, database, and temporary home, so worktrees can run this at the
same time. Nothing here contacts hardware.

## Choose how to run it

| Need | Command |
| --- | --- |
| Open pages, or look around over several steps | `mise run dev-agent` |
| One command, such as a script or a test, against a fresh instance | `qdash server exec` |
| Only the API, in a terminal of its own; the demo chip has no results | `mise run dev-api` |

Run `qdash` commands from the repository root as `mise exec -- uv run --no-sync qdash ...`. In the
DevContainer, drop `mise exec --` and use the command behind the task in `mise.toml`.

## Keep an instance running

1. Start it. The command returns once every service is ready and prints one JSON object on stdout,
   which holds no credential:

   ```bash
   mise run dev-agent
   ```

   It has `home`, `url`, `api_url`, `ui_url`, `prefect_url`, `mcp_url`, `ports`, `pid`,
   `instance_id`, `ephemeral`, `credentials_file`, and `logs_dir`. Note `home` and `ui_url` for the
   next steps. A failed start exits with 1 and shows the cause on stderr.

2. Call the API with the token of the generated admin. Define this function in the shell that
   uses it, with `QDASH_DEV_HOME` set to `home`. It pipes the token from `dev-token` to `curl`, so
   the token is in no file, no variable, and no process argument. `-q` and `--noproxy` keep a
   `.curlrc` or a proxy of the environment from receiving it:

   ```bash
   qdash_api() {
     mise exec -- uv run --no-sync qdash server dev-token --home "$QDASH_DEV_HOME" --json |
       jq -r --arg path "$1" '
         "url = \(.api_url + $path | tojson)",
         "header = \("Authorization: Bearer " + .access_token | tojson)",
         "header = \("X-Project-Id: " + .project_id | tojson)"' |
       curl -q --noproxy '*' -sS --fail-with-body --config -
   }
   qdash_api /metrics/chips/demo-16q/metrics | jq '.qubit_metrics.t1 | length'
   ```

3. For a UI change, sign in with a browser tool and open the pages. Pass the login on stdin, never
   as an argument, and do not print it:

   ```bash
   agent-browser open "$UI_URL/login"
   jq '[["find", "label", "User ID", "fill", .username],
        ["fill", "input[type=password]", .password], ["press", "Enter"]]' \
     "$QDASH_DEV_HOME/config/admin-credentials.json" | agent-browser batch > /dev/null
   ```

4. When something fails, check the services and their logs:

   ```bash
   mise exec -- uv run --no-sync qdash server status --home "$QDASH_DEV_HOME" --json
   mise exec -- uv run --no-sync qdash server logs --home "$QDASH_DEV_HOME" --list
   mise exec -- uv run --no-sync qdash server logs --home "$QDASH_DEV_HOME" --service server --tail 50
   ```

   `server` is the API process, `worker-stdout` the worker, `vite` the UI, and `supervisor` the
   start and stop of the services. `<redacted>` replaces a line that may hold a credential.

5. Edit and repeat from step 2. The API and the UI reload on their own.

6. Always stop it, also after a failure. This deletes its data:

   ```bash
   mise exec -- uv run --no-sync qdash server stop --home "$QDASH_DEV_HOME"
   ```

To do all of this in one script, let a trap stop the instance, and keep files the script needs in
a private directory instead of a fixed name in `/tmp`:

```bash
WORK=$(mktemp -d)  # mode 0700
trap '[ -z "${QDASH_DEV_HOME:-}" ] ||
  mise exec -- uv run --no-sync qdash server stop --home "$QDASH_DEV_HOME"; rm -rf "$WORK"' EXIT
QDASH_DEV_HOME=$(mise run dev-agent | jq -r .home)
```

## Run one command

`qdash server exec` starts an instance, runs the command after `--`, stops the instance, and
exits with the status of the command:

```bash
mise exec -- uv run --no-sync qdash server exec --dev --demo-seeded --no-ui --no-worker -- \
  bash -c 'curl -sf "$QDASH_API_URL/health"'
```

The command gets `QDASH_URL`, `QDASH_API_URL`, `QDASH_HOME`, `QDASH_LOGS_DIR`, and, when the
instance has a generated local admin login, `QDASH_CREDENTIALS_FILE`. `qdash server dev-token` and
`logs` need no `--home` inside it. The command runs in a session of its own, without the terminal,
and every process it leaves in its group is stopped. A `SIGKILL` of `exec` leaves the instance
running; stop it with `qdash server stop --home <home>`.

## Keep in mind

- `--demo-seeded` data is made up, tagged `demo-seed`. To check real task output, run the
  `qubex_emulator_calibration` workflow instead.
- `dev-token` works only for a running `--dev --ephemeral` instance on loopback. Do not work around
  a refusal: it means the instance is not a disposable one.
- Keep tokens and passwords out of chat, commits, pull requests, and screenshots.
- This does not replace `mise run check` before a push.

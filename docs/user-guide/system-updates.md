# System Updates

Deploy a stable branch or release tag after finishing running calibrations.

## Prepare the Update

Read the target release notes. Back up affected data and preserve `.env`, configuration, and
local source changes. A code rollback does not undo data migrations.

Before updating from a release older than v1.10.0, [pin the running MongoDB release](./mongodb-upgrade.md#check-and-pin-the-running-release).
If your deployment still runs an older MongoDB series, upgrade separately to MongoDB `9.0.8` or
later with FCV `9.0` before QDash v1.12.0 pins MongoDB 9.0 in `compose.yaml`.
Back up the stopped `agent-runtime-state` volume before a runtime upgrade that migrates conversations.

When upgrading from Copilot naming, move custom `config/copilot/` files to `config/agent/` and
rename `QDASH_COPILOT_PROFILE` to `QDASH_AGENT_PROFILE`. If you set `COPILOT_CONFIG_PATH`,
rename it to `AGENT_CONFIG_PATH` and point it at the moved configuration file. Update clients calling `/copilot/` to
`/agent/`; old routes have no aliases. Saved chats and instructions remain.

If you use a Python or TypeScript SDK with `[profiles.<name>]` in `config.toml`, back it up
and [migrate its profile tables](../reference/clients/python.md#migrate-nested-toml-profiles)
before using that file with the updated SDK or standalone pi-qdash. If both configuration
files exist, standalone pi now prefers TOML for file-based connections. Check the active
project with `/qdash-config` before starting a calibration. Keep `config.ini` for
`qdash-agent` and other applications using the legacy client.

For the first deployment with calibration sessions, follow the [coordinated upgrade procedure](./operations.md#upgrade-calibration-session-support)
before restarting any services.

## Select a Version

Run from the repository root:

```bash
git fetch origin --tags
git switch main
git pull --ff-only origin main
```

Or select a specific release with `git switch --detach v1.11.0`, replacing the example tag.
Resolve conflicting local changes before deploying.

## Deploy the Release

| Existing deployment | Command |
| --- | --- |
| Compose without bundled tunnel | `task deploy-local` |
| Compose with configured tunnel | `task deploy` |

Both commands run `task knowledge-pull`, which resets local knowledge to `origin/main` and may
delete and reclone the checkout on failure. Before deploying, merge knowledge changes upstream
or copy them outside `config/task-knowledge`.

Without Go Task, use `docker compose up -d --build`,
retaining your deployment's Compose files and profiles; this does not update knowledge or
add the tunnel profile.

## Verify the Deployment

Run `docker compose ps`, sign in, and check existing data and normal operations.
See [service addresses](./setup.md#verify-the-installation) and [logs](./operations.md#inspect-logs).

## Check Direct Service Access

When migrating from a release without Caddy, use `http://<host>:<UI_PORT>/api` and
`http://<host>:<UI_PORT>/prefect`. Remove overrides publishing `UI_PORT` on `ui`; Caddy now owns
that port. Use [container database shells](./operations.md#open-a-database-shell) for database access.

## Recover from a Failed Update

Follow release-specific recovery instructions before deploying an earlier tag. Restore backups
when required; selecting old source does not reverse stored-data or conversation migrations.
For session-aware releases, follow the [rollback precautions](./operations.md#upgrade-calibration-session-support).

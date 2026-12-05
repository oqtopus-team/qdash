---
title: "System Updates"
---

Deploy a stable branch or release tag after finishing running calibrations.

## Prepare the Update

Read the target release notes in `CHANGELOG.md` or
[GitHub Releases](https://github.com/oqtopus-team/qdash/releases) for version-specific breaking
changes and upgrade steps. Back up affected data and preserve `.env`, configuration, and local
source changes. A code rollback does not undo data migrations.

Before updating from a release older than v1.10.0, [pin the running MongoDB release](/v1.11/user-guide/mongodb-upgrade/#check-and-pin-the-running-release).
If your deployment still runs an older MongoDB series, upgrade separately to MongoDB `9.0.8` or
later with FCV `9.0` before QDash v1.12.0 pins MongoDB 9.0 in `compose.yaml`.
Back up the stopped `agent-runtime-state` volume before a runtime upgrade that migrates conversations.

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
See [service addresses](/v1.11/user-guide/setup/#verify-the-installation) and [logs](/v1.11/user-guide/operations/#inspect-logs).

## Check Direct Service Access

Caddy owns `UI_PORT` and proxies the API at `http://<host>:<UI_PORT>/api` and Prefect at
`http://<host>:<UI_PORT>/prefect`. Do not publish `UI_PORT` on `ui` in Compose overrides; remove
any existing `ui` port override so it does not conflict with Caddy. Databases do not publish host
ports; use [container database shells](/v1.11/user-guide/operations/#open-a-database-shell) for database access.

## Recover from a Failed Update

Follow release-specific recovery instructions before deploying an earlier tag. Restore backups
when required; selecting old source does not reverse stored-data or conversation migrations.
For session-aware releases, follow the [rollback precautions](/v1.11/user-guide/operations/#upgrade-calibration-session-support).

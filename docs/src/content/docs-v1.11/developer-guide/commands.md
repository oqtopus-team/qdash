---
title: "Developer Commands"
---

Run commands from the repository root. On the host, run checks and commits inside Nix
(`nix develop -c task check`); in the DevContainer, run them directly.

## Setup and Services

```bash
task -l                  # list tasks
task dev-local-setup     # install host-side Python/UI dependencies
task dev-local           # Caddy and Docker services + hot-reload API/UI
task dev-local-down      # stop host API/UI and local Docker Compose services
task deploy-local        # full Docker Compose stack
```

## Checks

```bash
task lint                # auto-fix Python and UI lint/format
task ci-lint             # check Python lint/format
task ci-typecheck        # ty type check
task test                # all Python tests
task test-api            # API tests
task test-workflow       # workflow tests
task test-client         # Python client tests
task test-sdk            # Python SDK tests
task test-client-ts      # TypeScript client checks
task test-sdk-ts         # TypeScript SDK generation check, typecheck, and tests
task ci-pi-packages      # pi extension and release-script checks
task ci-agent-runtime    # runtime tests and typecheck
task test-ui             # UI tests
task ci                  # Python lint, type checking, and tests
task check               # required before every push; Python, UI, workspace packages, secret scan
                         # task check-all is an alias
```

## Build and Generation

```bash
task generate            # task catalog, OpenAPI, clients, and both SDKs
task generate-task-catalog # workflow task metadata catalog
task build               # UI production build
task build-client-ts     # build the local TypeScript client for pi CLI development
task build-docs          # documentation build
task check-docs-links    # documentation build, links, and anchors
task check-docs-mermaid  # documentation build, every Mermaid diagram rendered in Chromium
```

## Secrets

```bash
task check-betterleaks-version
task scan-leaks
task scan-leaks-staged
task scan-secrets
```

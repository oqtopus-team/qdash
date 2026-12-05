---
title: "Testing"
---

Run the checks for the area you changed, then the full check before every push.

| Changed area | Command | Details |
| --- | --- | --- |
| API | `task test-api` | [API tests](/developer-guide/api/testing/) |
| Workflow | `task test-workflow` | [Workflow tests](/developer-guide/workflow/testing/) |
| UI | `task test-ui` | [UI tests](/developer-guide/ui/testing/) |
| Python client / SDK | `task test-client` / `task test-sdk` | [Client](/reference/clients/python/) |
| TypeScript client / SDK | `task test-client-ts` / `task test-sdk-ts` | [Client](/reference/clients/typescript/) |
| Pi extensions | `task ci-pi-packages` | [Packages](/developer-guide/agent/packages/) |
| Agent runtime | `task ci-agent-runtime` | [Architecture](/developer-guide/agent/architecture/) |
| Docs | `task build-docs`, `task check-docs-links` | [Writing guidelines](/developer-guide/docs-guidelines/) |

For a focused Python test, use `uv run pytest path/to/test_file.py -v`.
API contract changes also require `task generate` and tests for affected clients.
Mermaid changes require `task check-docs-mermaid`.

Before pushing, follow [Development Flow](/developer-guide/development-flow/#before-pushing):
run `nix develop -c task check` on the host, or `task check` in the DevContainer.

---
title: "Developer Guide"
---

Start with [Setup](/v1.11/developer-guide/setup/), make a change, then follow [Development Flow](/v1.11/developer-guide/development-flow/)
to test it and open a pull request. For product operation, use the [User Guide](/v1.11/user-guide/).

## Make a First Change

1. Complete [Setup](/v1.11/developer-guide/setup/), then create a [work branch](/v1.11/developer-guide/development-flow/#branch-strategy).
2. Choose a change below and follow its component guide.
3. Run the component's focused test, then the [pre-push check](/v1.11/developer-guide/development-flow/#before-pushing).
4. Open a pull request against `develop` and describe the behavior and verification.

## Find the Right Area

| Change | Start here |
| --- | --- |
| Understand the system | [Architecture](/v1.11/developer-guide/architecture/) and [Codebase](/v1.11/developer-guide/codebase/) |
| API or stored data | [API design](/v1.11/developer-guide/api/design/) |
| Pages and interactions | [UI architecture](/v1.11/developer-guide/ui/architecture/) |
| Calibration execution | [Workflow engine](/v1.11/developer-guide/workflow/engine-architecture/) |
| Chat and AI evaluation | [Agent architecture](/v1.11/developer-guide/agent/architecture/) |
| Documentation | [Writing guidelines](/v1.11/developer-guide/docs-guidelines/) |

Use [Commands](/v1.11/developer-guide/commands/) for task names, [Testing](/v1.11/developer-guide/testing/) to choose checks,
and [Reference](/v1.11/reference/) for APIs and data models.

Shared code follows the [datetime](/v1.11/developer-guide/conventions/datetime/),
[logging](/v1.11/developer-guide/conventions/logging/), and [credential scanning](/v1.11/developer-guide/conventions/credential-scan/) rules.

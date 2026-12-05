---
title: "Developer Guide"
---

Start with [Setup](/developer-guide/setup/), make a change, then follow [Development Flow](/developer-guide/development-flow/)
to test it and open a pull request. For product operation, use the [User Guide](/user-guide/).

## Make a First Change

1. Complete [Setup](/developer-guide/setup/), then create a [work branch](/developer-guide/development-flow/#branch-strategy).
2. Choose a change below and follow its component guide.
3. Run the component's focused test, then the [pre-push check](/developer-guide/development-flow/#before-pushing).
4. Open a pull request against `develop` and describe the behavior and verification.

## Find the Right Area

| Change | Start here |
| --- | --- |
| Understand the system | [Architecture](/developer-guide/architecture/) and [Codebase](/developer-guide/codebase/) |
| API or stored data | [API design](/developer-guide/api/design/) |
| Pages and interactions | [UI architecture](/developer-guide/ui/architecture/) |
| Calibration execution | [Workflow engine](/developer-guide/workflow/engine-architecture/) |
| Chat and AI evaluation | [Agent architecture](/developer-guide/agent/architecture/) |
| Documentation | [Writing guidelines](/developer-guide/docs-guidelines/) |

Use [Commands](/developer-guide/commands/) for task names, [Testing](/developer-guide/testing/) to choose checks,
and [Reference](/reference/) for APIs and data models.

Shared code follows the [datetime](/developer-guide/conventions/datetime/),
[unit handling](/developer-guide/conventions/units/), [logging](/developer-guide/conventions/logging/), and
[credential scanning](/developer-guide/conventions/credential-scan/) rules.

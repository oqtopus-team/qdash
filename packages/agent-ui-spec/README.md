# agent-ui-spec

This private workspace package holds the `render_ui` contract: the component catalog, the spec validation, and the plain-text fallback that the QDash Agent Runtime and the chat UI share. The runtime validates a model's spec with it before the tool succeeds, and the chat validates the stored spec again before rendering it.

It ships TypeScript source and is never published or built on its own. `agent-runtime/` and `ui/` depend on it as `@oqtopus-team/agent-ui-spec` through the root Bun workspace (`workspace:*`), and their Docker images copy it like the other workspace packages. Compose mounts nothing under `/app/packages`, so rebuild the runtime image after changing it.

Declare each library it imports in `package.json` with the range `ui/package.json` uses, so the lockfile resolves one copy for both ends. `agent-runtime/test/ui-tool.test.mjs` checks this, and `ui/src/lib/__tests__/agentUiSpec.test.ts` covers the validation.

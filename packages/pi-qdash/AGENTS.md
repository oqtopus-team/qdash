# pi-qdash

This package supplies QDash tools and skills to pi CLI and the QDash Agent Runtime.
Follow the repository-root `AGENTS.md` for shared policies, branches, checks,
commits, and documentation. See the [pi extension design guide](../../docs/src/content/docs/developer-guide/agent/extensions.mdx)
for architecture and the [package guide](../../docs/src/content/docs/developer-guide/agent/packages.mdx)
for development and releases.

- pi CLI and the QDash web Agent are both supported hosts. Shared tools, skills, and domain
  guidance belong here; presentation, sessions, context, and orchestration belong to each host.
  See [Supported hosts](../../docs/src/content/docs/developer-guide/agent/extensions.mdx#supported-hosts).
- Keep API access, redaction, rendering, and mechanical evidence extraction in `extensions/`.
- Keep calibration interpretation and workflows in `skills/`.
- New tools are read-only by default. Writes follow the existing approval gates.
- Never print tokens, passwords, or Cloudflare Access secrets in tool output.
- Update `../../docs/src/content/docs/reference/pi-qdash.mdx` when tools or commands change.
- Keep `extensions/qdash.ts` thin; helpers live in `extensions/lib/`, domain tools in `extensions/tools/`.
- Put a helper in the `extensions/lib/` subdirectory for its concern: `connection/`, `context/`,
  `query/`, `render/`, `guidance/`, `policy/`, `approval/`, `scripts/`, `session/`, `qcal/`,
  `figures/`, `forum/`, `analysis/`, or `reports/`. Do not add files directly under `lib/`.
  The QDash Agent Runtime imports some helpers by package subpath
  (`@oqtopus-team/pi-qdash/extensions/lib/...`), so update its imports when moving one.

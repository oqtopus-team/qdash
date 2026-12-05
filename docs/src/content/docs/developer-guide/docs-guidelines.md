---
title: "Documentation Guidelines"
---

Write the shortest page that lets its reader complete the task or make the change.

## Readers and Sections

The site is built with [Nimbus](https://nimbus-docs.com) on Astro. Pages live under
`docs/src/content/docs/`; a page's path there is its URL.

| Section | Purpose |
| --- | --- |
| `user-guide/` | Set up, operate, and use QDash |
| `developer-guide/` | Understand, change, and test the code |
| `reference/` | Look up settings, APIs, and data models |

Give each page one audience and one purpose. Link to another page instead of repeating it.
Keep setup and operations in the User Guide, implementation details in the Developer Guide.

## Writing for Users

Start with when to use the feature, then numbered steps. Use the exact **page** and **button**
names. Keep only decisions and caveats that change what the reader should do.

Leave out internal files, storage keys, and UI edge cases. Commands belong in setup and operations;
workflow code and client examples are appropriate when the reader must write them.

## Writing for Developers

State what the component owns, its essential rules and why they matter, where to change it,
and how to test it. Link to source for exhaustive implementation detail.
Do not narrate every branch, field, or test. Keep component tests with their component.

## Reference Pages

Use compact tables for settings and contracts. Keep required values, defaults, and limits.
Link to generated APIs or source schemas instead of maintaining a second copy.

## Every Page

- Start with a short title and a direct context sentence.
- Use short sentences, active voice, and one term for each concept.
- Show one useful example. Keep prerequisites and failure recovery next to the relevant step.
- Use headings for questions readers need answered, without numbered prefixes.
- Remove manual contents, summaries, roadmaps, empty checklists, and generic advice.
- Document current behavior and configuration; keep version-specific migration steps in
  `CHANGELOG.md` rather than permanent pages (except active data-upgrade procedures such as
  [MongoDB upgrades](/user-guide/mongodb-upgrade/)).
- Link related material where it is needed, without a separate list of repeated links.
- Aim for 40–100 lines. Longer setup procedures or references are fine when the extra detail is necessary.

### Links

Link to another page by its site path without the `/qdash` base and with a trailing slash,
such as `[Setup](/developer-guide/setup/#run-the-development-stack)`; the build adds the base.
Write a page as `.md` unless it uses a component, which needs `.mdx`.

### Diagrams and Media

Add a diagram only when it makes a relationship easier to understand. Use a fenced `mermaid`
block for small flows, or `<Diagram name="..." caption="..." />` in an `.mdx` page with SVGs in
`docs/diagrams/`. SVGs use the VitePress-named theme variables (`--vp-c-text-1`, `--vp-c-divider`,
and the others mapped in `docs/src/styles/globals.css`), `role="img"`, a descriptive
`aria-label`, and unique marker IDs.

Use screenshots or short GIFs when readers need to recognize a screen or follow an interaction.
Store them in `docs/public/images/guides/` and embed them with the base,
`![Signing in](/qdash/images/guides/login.gif)`. Use representative, non-sensitive data and
meaningful alt text. The text must remain useful without the media. Do not publish empty
placeholders.

## Checks

Verify commands, labels, defaults, and paths against the code. Preserve useful incoming anchors
when shortening a page. Never remove backup, access-control, hardware, or migration requirements
just to meet a length target.

```bash
task build-docs
(cd docs && bun run docs:check)
task check-docs-links
```

`docs:check` runs Nimbus's checks: configuration, frontmatter, MDX components, and links in
`.mdx` pages. `task check-docs-links` checks the links of every page in the built site.

After Mermaid changes, also run `task check-docs-mermaid`; the build alone does not parse diagrams.
Use `#59;` for semicolons in sequence messages. `task dev-local-setup` installs the link checker.

## Sidebar

Keep User Guide and Developer Guide as the main groups, with Reference under Developer Guide.
Order pages by the reader's task; collapse specialist groups. Each page needs a sidebar entry
in `sidebar.items` in `docs/astro.config.ts`. When moving a page, add its old path to
`REDIRECTS` in the same file; the build writes a redirect page for it.

## Versions

The site serves `latest`, built from `develop`, at the root, and each older release as a frozen
snapshot under `/<version>/`, such as `/v1.11/`. The header picker switches versions and keeps
the reader on the same page when it exists in both. Edit only `latest`; a snapshot changes only
to keep its build and links working.

To add a version, for example `v1.12` at its release tag:

1. Copy the pages of `latest` (or of the tag) to `docs/src/content/docs-v1.12/`. Prefix every
   internal link with the version (`/v1.12/user-guide/setup/`) so it stays in the snapshot.
2. Register `"docs-v1.12"` in `docs/src/content.config.ts` with the same `schemaFields`.
3. Copy `docs/src/pages/v1.11/` to `docs/src/pages/v1.12/` and replace the version in it.
4. Add `"v1.12"` to `versions.others` in `docs/astro.config.ts` and to the `exclude` list of
   `legacyRedirects`.
5. Run the checks below; the link and Mermaid checks cover every version.

To retire a version, add it to `versions.deprecated` to show a banner and drop it from default
search, or delete its folder, route, collection, and `versions` entry. The sidebar of a
version reuses `sidebar.items` and omits pages the version lacks
(`docs/src/lib/version-sidebar.ts`). Diagrams in `docs/diagrams/` and the API reference are
not versioned.

## Exceptions

Do not restructure machine-consumed task-knowledge templates. Community policies
(`CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`) stay in `docs/` for GitHub, follow
GitHub conventions, and are linked from the sidebar instead of published as pages.

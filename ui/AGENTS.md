# QDash UI

This directory holds the web UI, a Vite single-page app routed by TanStack Router. Follow the
repository-root `AGENTS.md` for shared policies, generated-code rules, checks, and commits. Read the
[UI guidelines](../docs/src/content/docs/developer-guide/ui/guidelines.mdx),
[UI architecture](../docs/src/content/docs/developer-guide/ui/architecture.mdx),
[UI testing](../docs/src/content/docs/developer-guide/ui/testing.mdx), and
[design policy](../docs/src/content/docs/developer-guide/ui/design-policy.mdx) before larger changes.

- Use Bun here. Install from the repository root (`bun install --frozen-lockfile`); the UI shares
  the root `bun.lock`, and dependency `overrides` belong in the root `package.json`.
- Never edit `src/client/` or `src/schemas/`; run `mise run generate` from the repository root
  after API contract changes.
- DaisyUI owns visuals, themes, and semantic colors; use the `daisyui` skill when writing
  markup. Use the Radix wrappers in `src/components/ui/` only for focus, keyboard,
  portal, dismissal, or positioning behavior.
- Build multi-field forms with React Hook Form and a Zod schema through
  `@hookform/resolvers/zod`. Mirror the backend schema's limits, such as lengths and ranges.
- Keep routes in `src/routes/` thin. Decompose a feature under `src/features/<feature>/`:
  data and interaction logic in hooks, sections in subcomponents, and a `*PageContent` entry.
- Keep `src/components/` for shared cross-app UI (`ui/`, `charts/`, `selectors/`, `layout/`).
  Primitives and charts never import from `src/features/`.
- Derive values from props, URL state, or query data during render; do not mirror them into
  `useState` and resync with `useEffect`.
- Declare a page's search params with route-level `validateSearch` (a Zod schema whose
  fields `.catch()` to defaults) and `stripSearchParams(defaults)`, read and written through a
  `getRouteApi` hook in `src/hooks/url-state/`. Bind a text input to a search param with
  `useSearchTextInput`. Keep existing parameter names, defaults, and default omission so shared
  links keep working. See the URL search params section of the UI guidelines.

## Toolchain

- The UI runs on Vite+ (`vite-plus`): `vp dev`, `vp build`, `vp test`, `vp lint`, and `vp fmt`
  behind the `package.json` scripts. `vite.config.ts` holds the Vite, test, `lint`, and `fmt`
  settings; there is no separate Vitest, Oxlint, or Oxfmt config file.
- Import test APIs from `vite-plus/test`, not `vitest`. The direct `vitest` devDependency stays
  pinned to the version `vite-plus` bundles, because `vitest-pool-fastforks` and the
  `@testing-library/jest-dom` matcher types need it.

## Tests

- A `*.test.tsx` file runs in `happy-dom`; a `*.test.ts` file runs in Node. Add
  `// @vitest-environment happy-dom` to a `.test.ts` file only when it needs the DOM or
  `renderHook`.
- Advance fake timers to test retries, polling, and debounce; never wait in real time.
- Assert `expectNoA11yViolations()` from `@/test/a11y` when adding or changing a dialog,
  form, icon-only button, or other interactive structure.
- Fix React `act()` and key warnings instead of silencing them.

## Guardrails

`tests/infra/test_code_quality_guardrails.py` fails on palette `bg-*-50` backgrounds, new
`as unknown as` casts, and files that grow past their line limit. Use semantic DaisyUI colors
or a translucent tint with `text-base-content`, narrow types instead of casting, and lower
the file's baseline entry when you shrink or split it. Keep `knip` clean without suppressions.

Run `mise run test-ui` while iterating, then `mise exec -- ./scripts/ci.sh ci-ui` (tests, typecheck, lint, format,
`knip`, audit) and `mise exec -- ./scripts/ci.sh ci-ui-build` for build-affecting changes.

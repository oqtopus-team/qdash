---
title: "UI Development Guidelines"
---

Use the shared components and styling rules so new features fit the rest of QDash.

## Place Files by Responsibility

Keep routes thin and rendering in named `*PageContent` components. Use the locations in
[UI Architecture](/developer-guide/ui/architecture/#responsibility-boundaries); never edit generated clients or
schemas. Reuse `TaskResultPreviewSidebar` for result previews.
Split a component before it grows past about 800 to 1,000 lines: move data and interaction
logic into hooks and sections into subcomponents under the feature's folder in
`ui/src/components/features/`.

## Name and Export Modules

Use PascalCase for components and contexts, `useCamelCase` for hooks, and camelCase for utilities.
Ordinary modules use named exports; `page.tsx` and `layout.tsx` use default exports.
Use established aliases: `@/contexts`, `@/hooks/url-state`, `@/lib/utils`, `@/client`, and `@/schemas`.

## Keep Boundaries Explicit

Follow [state ownership](/developer-guide/ui/architecture/#state-ownership). DaisyUI provides visual components;
shared Radix wrappers provide focus, dismissal, portals, and keyboard behavior. Reuse the root
`TooltipProvider`. Navigation links need clear labels. In the collapsed desktop sidebar, show
those labels in tooltips on hover and keyboard focus; omit them when labels are visible or in
the mobile More sheet.
Chat links alone use `LinkHoverCardProvider`; external links are described without fetching them.
Inline autocomplete keeps focus in its text field and uses combobox/listbox semantics.
Compute values that follow from props, URL state, or query data during render. Do not copy them
into `useState` and resync with `useEffect`; the copy lags a render and drifts when a source
changes.

## Set Type with Three Sizes and Two Weights

| Role | Classes |
| --- | --- |
| Page title | `text-xl font-medium` |
| Section, card, dialog title | `text-sm font-medium` |
| Body, labels, controls | `text-sm` |
| Supporting text | `text-xs text-base-content/60` |
| Stat numeral | `stat-value` |

Use sentence case, regular or medium weight, and no arbitrary or responsive text sizes.
Geist fonts come from `ui/src/app/layout.tsx`; libraries needing explicit fonts use
`ui/src/lib/fonts.ts`. Editors, error pages, sign-in heroes, and scalable topology cells have
special sizing needs.

## Write Interface Copy

Use the navigation label as the page title. Keep descriptions to one line. Labels, buttons,
headings, and placeholders omit final periods and exclamation marks.

## Keep Surfaces Flat

Use borders and spacing, not gradients, glow, hover lifts, or decorative animation.
Theme tokens own corner radii: `--radius-field` for controls and `--radius-box` for panels.
Do not override button radii or use obsolete DaisyUI 4 color variables.
Use semantic status colors and reserve primary emphasis for an action or selection.
DaisyUI switches themes with `data-theme`, not Tailwind's `dark:` variant, so light-only classes
such as `bg-red-50` or `text-amber-800` stay light in dark themes. Use semantic tokens
(`bg-error/10`, `text-success`) or a translucent tint with `text-base-content`, such as
`bg-amber-500/15 text-base-content`.
Render target IDs with `QubitTile` and icons with Lucide, not emoji.

## Space Icon Buttons Optically

A labeled `.btn` marks its direct-child icon or replacement spinner with
`data-icon="inline-start"` or `data-icon="inline-end"`. The shared CSS owns icon size, gap, and
optical padding; do not add competing size or gap utilities. Icon-only buttons use
`btn-square` or `btn-circle`, an accessible name, and no `data-icon` hook.
Start-aligned rows and conditionally rendered labels follow the existing spacing exceptions.

## Label Checkboxes and Radios with the Whole Row

Put a labeled checkbox, radio, or toggle directly inside a `choice-field` label. Checkboxes and
radios precede their text; radio groups share a name. Do not combine `choice-field` with DaisyUI's
`label` class or add vertical margins to the control. Unlabeled controls need `aria-label`.

## Size Controls That Share a Row

Use matching DaisyUI size steps for inputs, selects, and buttons; do not force their height.
React-Select uses `useSelectStyles` or `getDaisySelectStyles`, without call-site height overrides.

## Validate Forms with React Hook Form and Zod

Build a form with more than one field with React Hook Form and a Zod schema passed through
`zodResolver` from `@hookform/resolvers/zod`. Mirror the backend schema's limits, such as
required fields, lengths, and numeric ranges, so the form rejects what the API would reject.
Show field errors next to their inputs. Check a new or changed form with
`expectNoA11yViolations()`, as described in [Check Accessibility](/developer-guide/ui/testing/#check-accessibility).

## Draw Charts from One Theme

Use `ui/src/components/charts/Plot.tsx` and `ui/src/lib/chartTheme.ts`. Set chart-specific axes,
ranges, and titles, not duplicate background, grid, or legend colors. Use the shared series
palette with `useIsDarkTheme()`; fetched figures with their own background retain their colors.

## Write TypeScript

Use strict types and discriminated unions for finite states. Import API types from `@/schemas`.
Narrow `unknown` at external boundaries; avoid `any`, blanket assertions, and duplicate interfaces.

## Run the Development Loop

Complete [Developer Setup](/developer-guide/setup/), including `.env` and the MongoDB version, before
`task dev-local-setup` and `task dev-local`. Use Bun in `ui/`.
Follow [UI Testing](/developer-guide/ui/testing/) for checks.

## Regenerate the API Client

Run `task generate` after contract changes and review the generated diff.
[API Integration](/developer-guide/ui/api-integration/) covers hooks and invalidation.

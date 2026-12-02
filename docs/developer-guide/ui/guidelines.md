# UI Development Guidelines

Use the shared components and styling rules so new features fit the rest of QDash.

## Place Files by Responsibility

Keep routes thin and rendering in named `*PageContent` components. Use the locations in
[UI Architecture](./architecture.md#responsibility-boundaries); never edit generated clients or
schemas. Reuse `TaskResultPreviewSidebar` for result previews.
Split a component before it grows past about 800 to 1,000 lines: move data and interaction
logic into hooks and sections into subcomponents under the feature's folder in
`ui/src/components/features/`.

## Name and Export Modules

Use PascalCase for components and contexts, `useCamelCase` for hooks, and camelCase for utilities.
Ordinary modules use named exports; `page.tsx` and `layout.tsx` use default exports.
Use established aliases: `@/contexts`, `@/hooks/url-state`, `@/lib/utils`, `@/client`, and `@/schemas`.

## Keep Boundaries Explicit

Follow [state ownership](./architecture.md#state-ownership). DaisyUI provides visual components;
shared Radix wrappers provide focus, dismissal, portals, and keyboard behavior. Reuse the root
`TooltipProvider`. Navigation links need clear labels. In the collapsed desktop sidebar, show
those labels in tooltips on hover and keyboard focus; omit them when labels are visible or in
the mobile More sheet.
Chat links alone use `LinkHoverCardProvider`; external links are described without fetching them.
Inline autocomplete keeps focus in its text field and uses combobox/listbox semantics.
Compute values that follow from props, URL state, or query data during render. Do not copy them
into `useState` and resync with `useEffect`; the copy lags a render and drifts when a source
changes.

## Build Multi-Field Forms with React Hook Form and Zod

Use React Hook Form with a Zod schema when a form submits several fields, validates input,
checks one field against another, or normalizes values before the request. `ForumCategoryForm`
is a small example. Keep a search box, a filter, a toggle, a single-value control, or a single
file input on local or URL state; a form library adds code there without catching an error.

- The Zod schema is the source of truth for validation and normalization. When it trims or
  converts values, type `useForm` with `z.input` and `z.output` so the submit handler receives
  request-ready values. Keep the schema beside its form, or move it to a sibling `*Schema.ts`
  when it is shared or large, as `flowMetadataSchema.ts` and `taskRunSchema.ts` are.
- The form holds the values its schema validates. Search text, open panels, layout, and a code
  editor's buffer stay in React state or URL state, even when the request also sends the buffer.
- A rule that depends on loaded query data belongs in a schema factory memoized on that data,
  as `FlowSchedulePanel` does to reject a duplicate cron expression. When the rule cannot live in
  the schema, check it in the submit handler and report it with `setError` on the field, as
  `CreateChipModal` does for a missing topology.
- A validation error appears under its field. Set `aria-invalid` on the control, render the
  message with a stable `id`, and reference that `id` from `aria-describedby` while the error
  shows. Add `noValidate` to the `<form>` so browser bubbles do not replace the schema messages.
- When a keyboard shortcut or a collapsed panel can submit, set `shouldFocusError: false`, reveal
  the first invalid field, then focus it, as `WorkflowEditorPageContent` does for Cmd/Ctrl+S.
- A submission or server error stays out of the field errors. Show it in a DaisyUI `alert` with
  `role="alert"` and clear it on the next submission, or report it in a toast. A server error
  about one field, such as a name conflict, also marks that field with `aria-invalid` and
  `aria-describedby`, as `NewFlowPageContent` does. Never use a toast for a validation message.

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

## Draw Charts from One Theme

Use `ui/src/components/charts/Plot.tsx` and `ui/src/lib/chartTheme.ts`. Set chart-specific axes,
ranges, and titles, not duplicate background, grid, or legend colors. Use the shared series
palette with `useIsDarkTheme()`; fetched figures with their own background retain their colors.

## Write TypeScript

Use strict types and discriminated unions for finite states. Import API types from `@/schemas`.
Narrow `unknown` at external boundaries; avoid `any`, blanket assertions, and duplicate interfaces.

## Run the Development Loop

Complete [Developer Setup](../setup.md), including `.env` and the MongoDB version, before
`task dev-local-setup` and `task dev-local`. Use Bun in `ui/`.
Follow [UI Testing](./testing.md) for checks.

## Regenerate the API Client

Run `task generate` after contract changes and review the generated diff.
[API Integration](./api-integration.md) covers hooks and invalidation.

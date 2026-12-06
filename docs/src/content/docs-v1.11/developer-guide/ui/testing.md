---
title: "UI Testing"
---

Use focused Vitest tests for behavior and the UI checks for shared or production boundaries.

## Run Tests

From the repository root:

```bash
task test-ui
task ci-ui
task ci-ui-build
```

`ci-ui` includes tests, Next.js type generation, TypeScript, lint, formatting, unused-code checks,
and dependency audit. The production build is separate. Run it for route, provider, import,
server/client boundary, or build configuration changes.

For a focused test, run from `ui/`:

```bash
bun run test:run src/components/ui/__tests__/Dialog.test.tsx
```

## Test Observable Behavior

Place tests in a sibling `__tests__/` directory. Reuse `ui/vitest.setup.ts` browser mocks.
A `.test.tsx` file runs in happy-dom and a `.test.ts` file runs in Node, which starts faster. A
`.test.ts` file that needs `window`, `document`, storage, or `renderHook` starts with
`// @vitest-environment happy-dom`. To test a retry or poll delay, advance fake timers instead of
waiting for the real delay.
Render, act, and assert by role, label, or visible text. Cover the states the component owns:
loading, empty, error, success, pending actions, validation, keyboard behavior, and URL changes.
Use `findBy*` or `waitFor`, never fixed sleeps.

Mock generated hooks for feature composition, not the component under test. For query behavior,
use a fresh query client with retries disabled for expected failures. Reset spies and globals.

## Check Accessibility

`expectNoA11yViolations()` from `@/test/a11y` runs [axe-core](https://github.com/dequelabs/axe-core)
on the rendered document and fails the test on any `serious` or `critical` violation. The
failure lists the rule ID, impact, help URL, and target selectors. Await it after the
component reaches the state under test, such as an open dialog, menu, or tooltip, or a form
showing validation errors:

```tsx
import { render } from "@testing-library/react";
import { it, vi } from "vitest";

import { ConfirmDialog } from "@/components/ui/ConfirmDialog";
import { expectNoA11yViolations } from "@/test/a11y";

it("keeps the open dialog accessible", async () => {
  render(
    <ConfirmDialog
      open
      title="Delete flow"
      description="This flow will be removed permanently."
      confirmLabel="Delete"
      destructive
      onConfirm={vi.fn()}
      onOpenChange={vi.fn()}
    />,
  );
  await expectNoA11yViolations();
});
```

`src/components/ui/__tests__/primitives.a11y.test.tsx` covers the shared Radix primitives.
Add a check to a feature's existing test when you add a dialog, form, icon-only button, or
other interactive structure. The check runs in `task test-ui` and frontend CI.

The helper skips checks that happy-dom cannot evaluate, so it does not replace a check in a
real browser:

- It turns off rules that need layout or computed color, such as `color-contrast` and
  `target-size`.
- It turns off document rules that the root layout owns, such as `document-title` and
  `html-has-lang`.
- It does not check background content that an open Radix modal layer hides with
  `data-aria-hidden`. Check that content in its closed state.
- It does not check the `<selectedcontent>` button of a customizable `<select>`, which
  happy-dom leaves empty.

To skip another rule for one check, pass it as an option and explain why in a comment.
Prefer fixing the markup.

```tsx
await expectNoA11yViolations(document, { disableRules: ["rule-id"] });
```

## Check Types and Static Rules

From `ui/`:

```bash
bunx next typegen
bun run typecheck
bun run lint
bun run fmt:check
bun run knip
```

Fix the cause rather than adding blanket type or lint suppressions.

## Audit Exceptions

`.github/scripts/audit-exceptions.mjs` allows only approved advisory IDs in `AUDIT_EXCEPTIONS`.
Other advisories and failed registry requests fail the check. Exceptions expire within 14 days;
renewal needs a new assessment and maintainer approval.

The current `picomatch` exception, GHSA-fc5q-39xc-vjpf, expires on 2026-12-02 at 00:00 UTC.
Its extglob ReDoS risk is limited to patterns from checked-in tooling configuration; a malicious
pattern could stall a tool run. Next.js's bundled copy uses the fixed `images.remotePatterns`
configuration. Remove the exception when a patched version is installed or this exposure changes.

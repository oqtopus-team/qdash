import axe from "axe-core";
import type { ImpactValue, Result, RunOptions } from "axe-core";
import { expect } from "vite-plus/test";

const BLOCKING_IMPACTS: ReadonlySet<ImpactValue> = new Set(["serious", "critical"]);

// happy-dom computes no layout or colors, so axe cannot judge these rules there; they would
// either pass vacuously or report noise. Check them in a real browser instead.
const LAYOUT_DEPENDENT_RULES = ["color-contrast", "color-contrast-enhanced", "target-size"];
// An open Radix modal layer (Dialog, DropdownMenu) marks everything outside it, including its
// focus guards, with data-aria-hidden and keeps focus inside with a focus trap. An open Base UI
// combobox likewise hides everything but its input and popup, marking the hidden subtrees with
// data-base-ui-inert, and closes when focus leaves. axe would report that background as
// focusable aria-hidden content; check it in its closed state instead.
const MODAL_BACKGROUND_SELECTOR = '[data-aria-hidden="true"], [data-base-ui-inert]';
// A customizable select's button (SelectedLabel) shows the chosen option through
// <selectedcontent>, which happy-dom leaves empty; a browser fills it and names the button
// from the select.
const SELECT_BUTTON_SELECTOR = "select > button:has(> selectedcontent)";
// Base UI (Floating UI) brackets a popup with focus guards: aria-hidden spans with
// tabindex="0" that only redirect Tab back into the popup and never hold focus.
const FOCUS_GUARD_SELECTOR = "[data-base-ui-focus-guard]";
// The root layout owns <title> and <html lang>; a rendered component never does.
const DOCUMENT_RULES = ["document-title", "html-has-lang", "html-lang-valid"];

interface A11yCheckOptions {
  /** axe rule IDs to skip for this check, with the reason recorded at the call site. */
  disableRules?: string[];
}

function formatViolation(violation: Result): string {
  const targets = violation.nodes.map((node) => `    - ${node.target.join(" ")}`).join("\n");
  return [
    `[${violation.impact}] ${violation.id}: ${violation.help}`,
    `  ${violation.helpUrl}`,
    targets,
  ].join("\n");
}

/** Runs axe-core and returns the serious and critical violations. */
export async function findBlockingA11yViolations(
  context: Element | Document = document,
  { disableRules = [] }: A11yCheckOptions = {},
): Promise<Result[]> {
  const rules: RunOptions["rules"] = {};
  for (const id of [...LAYOUT_DEPENDENT_RULES, ...DOCUMENT_RULES, ...disableRules]) {
    rules[id] = { enabled: false };
  }
  const results = await axe.run(
    {
      include: [context],
      exclude: [MODAL_BACKGROUND_SELECTOR, SELECT_BUTTON_SELECTOR, FOCUS_GUARD_SELECTOR],
    },
    { rules, resultTypes: ["violations"] },
  );
  return results.violations.filter(
    (violation) => violation.impact != null && BLOCKING_IMPACTS.has(violation.impact),
  );
}

/**
 * Fails the test when axe-core reports a serious or critical violation. Check the whole
 * document by default so portalled dialogs, menus, and tooltips are included.
 */
export async function expectNoA11yViolations(
  context: Element | Document = document,
  options?: A11yCheckOptions,
): Promise<void> {
  const violations = await findBlockingA11yViolations(context, options);
  // Compare formatted strings so a failure prints the rule, impact, help URL, and targets
  // instead of a diff of axe's full result objects.
  expect(violations.map(formatViolation), "serious or critical axe-core violations").toEqual([]);
}

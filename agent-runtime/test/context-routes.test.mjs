import assert from "node:assert/strict";
import { test } from "node:test";

import { focusText, MAX_FOCUS_CHARS } from "../src/server/context-routes.ts";

test("a focus is limited in code points, as the API's Pydantic max_length counts them", () => {
  // Each emoji is one code point but two UTF-16 units: 2,000 of them are 4,000 `.length`.
  const emoji = "\u{1F600}".repeat(MAX_FOCUS_CHARS);
  assert.equal(focusText(emoji), emoji);
  assert.equal(focusText(`${emoji}\u{1F600}`), null);
  assert.equal(focusText("a".repeat(MAX_FOCUS_CHARS)), "a".repeat(MAX_FOCUS_CHARS));
  assert.equal(focusText("a".repeat(MAX_FOCUS_CHARS + 1)), null);
});

test("a blank or unset focus is undefined and a non-string one is invalid", () => {
  assert.equal(focusText(undefined), undefined);
  assert.equal(focusText(null), undefined);
  assert.equal(focusText("   "), undefined);
  assert.equal(focusText("  keep Q12  "), "keep Q12");
  assert.equal(focusText(42), null);
});

import assert from "node:assert/strict";
import { test } from "node:test";

import { scrubSecrets } from "../src/index.ts";

test("scrubSecrets replaces raw and JSON-escaped forms of a secret", () => {
  const secret = 'to"ken\\with\nescapes';
  const json = JSON.stringify({ detail: `bad ${secret}` });
  assert.equal(scrubSecrets(json, [secret]), '{"detail":"bad [redacted]"}');
  assert.equal(scrubSecrets(`raw ${secret}!`, [secret]), "raw [redacted]!");
});

test("scrubSecrets prefers the longest of overlapping secrets", () => {
  assert.equal(scrubSecrets("abc-abcdef", ["abc", "abcdef"]), "[redacted]-[redacted]");
  assert.equal(scrubSecrets("xabcdefx", ["abcdef", "cde"]), "x[redacted]x");
});

test("scrubSecrets does not rescan its own replacement", () => {
  // Secrets that occur inside "[redacted]" must not corrupt the marker.
  assert.equal(scrubSecrets("a red b", ["red", "act", "["]), "a [redacted] b");
  assert.equal(scrubSecrets("x[y", ["[", "redacted"]), "x[redacted]y");
});

test("scrubSecrets ignores empty and duplicate secrets and treats regex syntax literally", () => {
  assert.equal(scrubSecrets("keep", ["", ""]), "keep");
  assert.equal(scrubSecrets("keep", []), "keep");
  assert.equal(scrubSecrets("s3cr3t s3cr3t", ["s3cr3t", "s3cr3t", ""]), "[redacted] [redacted]");
  assert.equal(scrubSecrets("a.b axb (x)+", ["a.b", "(x)+"]), "[redacted] axb [redacted]");
});

test("scrubSecrets reads secrets from any iterable at call time", () => {
  const secrets = new Set(["one"]);
  assert.equal(scrubSecrets("one two", secrets), "[redacted] two");
  secrets.add("two");
  assert.equal(scrubSecrets("one two", secrets), "[redacted] [redacted]");
});

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { test } from "node:test";
import { isDocsMarkdown, main, selectLinkInputs } from "./docs-link-inputs.mjs";

const PAGES = "docs/src/content/docs";
const tracked = [
  `${PAGES}/index.mdx`,
  `${PAGES}/reference/pi-qdash.mdx`,
  "docs/public/logo.svg",
];

function select(eventName, changed, exists = () => true) {
  return selectLinkInputs({
    eventName,
    changedFiles: () => changed,
    trackedFiles: () => tracked,
    exists,
  });
}

test("site pages and repository-only docs Markdown are link-check inputs", () => {
  for (const path of [
    `${PAGES}/index.mdx`,
    `${PAGES}/user-guide/setup/index.mdx`,
    "docs/src/content/docs-v1.11/index.mdx",
    "docs/src/content/docs-v1.11/user-guide/setup/index.md",
    "docs/demos/README.md",
    "docs/demos/video/README.md",
    "docs/CONTRIBUTING.md",
    "docs/CODE_OF_CONDUCT.md",
    "docs/SECURITY.md",
  ]) {
    assert.equal(isDocsMarkdown(path), true, path);
  }
  for (const path of [
    "docs/AGENT.md",
    "docs/CLAUDE.md",
    "docs/src/components/README.md",
    "docs/src/components/ui/version-switcher/README.md",
    "docs/public/logo.svg",
    "docs/oas/openapi.json",
    `${PAGES}/notes.txt`,
    "docs/src/content/partials/note.mdx",
    "docs/src/content/docs-v1.11.md",
  ]) {
    assert.equal(isDocsMarkdown(path), false, path);
  }
});

test("a pull request that changes pages checks only those pages", () => {
  assert.deepEqual(
    select("pull_request", [`${PAGES}/reference/pi-qdash.mdx`, "docs/public/logo.svg"]),
    {
      scope: "changed",
      files: [`${PAGES}/reference/pi-qdash.mdx`],
    },
  );
});

test("a pull request without page changes checks the complete page set", () => {
  assert.deepEqual(select("pull_request", []), {
    scope: "full",
    files: [`${PAGES}/index.mdx`, `${PAGES}/reference/pi-qdash.mdx`],
  });
});

test("scheduled and manual runs check the complete page set", () => {
  for (const eventName of ["schedule", "workflow_dispatch"]) {
    const changedFiles = () => assert.fail("changed files must not be read");
    const result = selectLinkInputs({
      eventName,
      changedFiles,
      trackedFiles: () => tracked,
      exists: () => true,
    });
    assert.equal(result.scope, "full");
  }
});

test("an empty complete page set fails", () => {
  assert.throws(
    () =>
      selectLinkInputs({
        eventName: "schedule",
        changedFiles: () => [],
        trackedFiles: () => [],
        exists: () => true,
      }),
    /No tracked Markdown files/,
  );
});

test("a selected file that does not exist fails", () => {
  assert.throws(
    () =>
      select("pull_request", [`${PAGES}/missing.mdx`], (path) => path !== `${PAGES}/missing.mdx`),
    /do not exist: docs\/src\/content\/docs\/missing\.mdx/,
  );
});

test("a pull request run without commit SHAs fails", () => {
  const errors = [];
  const status = main(["inputs"], {
    env: { GITHUB_EVENT_NAME: "pull_request" },
    writeFile: () => assert.fail("inputs must not be written"),
    error: (line) => errors.push(line),
  });
  assert.equal(status, 1);
  assert.match(errors.join("\n"), /BASE_SHA and HEAD_SHA/);
});

function gitIn(dir, ...args) {
  const result = spawnSync("git", args, { cwd: dir, encoding: "utf8" });
  assert.equal(result.status, 0, result.stderr);
  return result.stdout.trim();
}

test("main selects changed pages from a real git range and reports the scope", (t) => {
  const dir = mkdtempSync(join(tmpdir(), "docs-link-inputs-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  gitIn(dir, "init", "--quiet");
  gitIn(dir, "config", "user.email", "test@example.com");
  gitIn(dir, "config", "user.name", "Test");
  gitIn(dir, "config", "commit.gpgsign", "false");
  mkdirSync(join(dir, PAGES, "reference"), { recursive: true });
  writeFileSync(join(dir, PAGES, "index.mdx"), "# Home\n");
  writeFileSync(join(dir, PAGES, "reference/old.mdx"), "# Old\n");
  gitIn(dir, "add", ".");
  gitIn(dir, "commit", "--quiet", "-m", "base");
  const base = gitIn(dir, "rev-parse", "HEAD");
  // A link-free page change and a non-ASCII file name, which git quotes without -z.
  writeFileSync(join(dir, PAGES, "reference/old.mdx"), "# Old\n\nNo links here.\n");
  writeFileSync(join(dir, PAGES, "reference/日本語.mdx"), "# Page\n");
  gitIn(dir, "rm", "--quiet", `${PAGES}/index.mdx`);
  gitIn(dir, "add", ".");
  gitIn(dir, "commit", "--quiet", "-m", "head");
  const head = gitIn(dir, "rev-parse", "HEAD");

  const inputs = join(dir, "inputs");
  const output = join(dir, "github-output");
  const status = main([inputs], {
    env: {
      GITHUB_EVENT_NAME: "pull_request",
      BASE_SHA: base,
      HEAD_SHA: head,
      GITHUB_OUTPUT: output,
    },
    spawn: (command, args, options) => spawnSync(command, args, { ...options, cwd: dir }),
    exists: (path) => existsSync(join(dir, path)),
    log: () => {},
  });

  assert.equal(status, 0);
  assert.equal(
    readFileSync(inputs, "utf8"),
    `${PAGES}/reference/old.mdx\n${PAGES}/reference/日本語.mdx\n`,
  );
  assert.equal(readFileSync(output, "utf8"), "scope=changed\n");
});

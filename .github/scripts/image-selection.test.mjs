import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { changeSource, imagePlan, loadCatalog, pathPattern, promotedImageTags, selectImages } from "./image-selection.mjs";

const catalog = loadCatalog();
const before = "a".repeat(40);
const sha = "b".repeat(40);
const allCore = catalog.core.map((image) => image.name);
const allEmulators = catalog.emulators.map((image) => image.name);
const push = (overrides = {}) => ({ event: "push", ref: "refs/heads/develop", sha, ...overrides });
const select = (...files) => selectImages(catalog, files);

test("path globs match across directories only with **", () => {
  assert.ok(pathPattern("ui/**").test("ui/src/main.tsx"));
  assert.ok(pathPattern(".github/scripts/image-*").test(".github/scripts/image-selection.mjs"));
  assert.ok(!pathPattern(".github/scripts/image-*").test(".github/scripts/image-x/y.mjs"));
  assert.ok(!pathPattern("uv.lock").test("plugins/qdash-qibocal-emulator/uv.lock"));
  assert.ok(!pathPattern("ui/**").test("uix/file"));
});

test("a develop push compares each image with its published revision", () => {
  const git = { diff: () => ["ui/a.ts"], isAncestor: () => true };
  const source = changeSource(push({ publishedRevisions: { "qdash-ui": before }, git }));
  assert.equal(source.head, sha);
  assert.deepEqual(source.publishedRevisions, { "qdash-ui": before });
});

test("a release tag or a manual run rebuilds everything", () => {
  const unused = { diff: () => assert.fail("diff called"), isAncestor: () => assert.fail("isAncestor called") };
  assert.equal(changeSource(push({ ref: "refs/tags/v1.2.3", git: unused })), null);
  assert.equal(changeSource(push({ event: "workflow_dispatch", git: unused })), null);
  assert.equal(changeSource(push({ sha: "", git: unused })), null);
  assert.deepEqual(selectImages(catalog, null), { core: allCore, emulators: allEmulators });
});

// develop: R0 (published betas) -> A (core change, its build still pending) -> B (plugin change).
const r0 = "0123456789abcdef0123456789abcdef01234567";
const commitA = "a".repeat(40);
const commitB = "b".repeat(40);
const commits = [r0, commitA, commitB];
const changesOf = {
  [commitA]: ["src/qdash/api/routers/flow.py"],
  [commitB]: ["plugins/qdash-qibocal-emulator/src/qdash_qibocal_emulator/tasks.py"],
};
const history = (head) => ({
  head,
  isAncestor: (older, newer) => {
    assert.equal(newer, head);
    return commits.includes(older) && commits.indexOf(older) <= commits.indexOf(newer);
  },
  diffBetween: (from, to) =>
    commits.slice(commits.indexOf(from) + 1, commits.indexOf(to) + 1).flatMap((commit) => changesOf[commit]),
});
const everyImage = (revision) => Object.fromEntries([...allCore, ...allEmulators].map((name) => [name, revision]));

test("a plugin push while a core push is still building rebuilds the base too", () => {
  // A's qdash-api is not published yet, so qdash-api's beta still comes from R0.
  const selection = selectImages(catalog, { ...history(commitB), publishedRevisions: everyImage(r0) });
  assert.ok(selection.core.includes("qdash-api"));
  assert.ok(selection.core.includes("qdash-worker-base-py312"));
  assert.ok(selection.emulators.includes("qdash-qibocal-emulator-api"));
  // The emulator builds FROM this run's API, not the stale beta.
  const plan = imagePlan(catalog, selection, { shouldPush: true, version: "1.2.3-beta.9" });
  const api = plan.emulator_builds.find(({ image }) => image.name === "qdash-qibocal-emulator-api");
  assert.equal(api.image["base-tag"], "1.2.3-beta.9");
});

test("a plugin push after the core push published builds only the plugin on the fresh beta", () => {
  const selection = selectImages(catalog, { ...history(commitB), publishedRevisions: everyImage(commitA) });
  assert.deepEqual(selection, {
    core: [],
    emulators: ["qdash-qibocal-emulator-api", "qdash-qibocal-emulator-worker"],
  });
  const plan = imagePlan(catalog, selection, { shouldPush: true, version: "1.2.3-beta.9" });
  assert.ok(plan.emulator_builds.every(({ image }) => image["base-tag"] === "beta"));
});

test("an emulator whose base moved since its own build follows the base", () => {
  // qdash-api's beta has A's change, but the emulator API's newest beta was built on R0.
  const published = { ...everyImage(commitA), "qdash-qibocal-emulator-api": r0 };
  const selection = selectImages(catalog, { ...history(commitA), publishedRevisions: published });
  assert.deepEqual(selection, { core: [], emulators: ["qdash-qibocal-emulator-api"] });
});

test("an image with no published revision, or one develop does not descend from, is rebuilt", () => {
  const diverged = "c".repeat(40);
  const published = { ...everyImage(commitB), "qdash-ui": diverged };
  delete published["qdash-metric-runner"];
  delete published["qdash-tergite-emulator-worker"];
  const selection = selectImages(catalog, { ...history(commitB), publishedRevisions: published });
  assert.deepEqual(selection, {
    core: ["qdash-ui", "qdash-metric-runner"],
    emulators: ["qdash-tergite-emulator-worker"],
  });
});

test("a docs-only change builds no image", () => {
  assert.deepEqual(select("docs/src/content/docs/index.mdx", "CHANGELOG.md"), { core: [], emulators: [] });
});

test("the root Dockerfile and the qdash wheel's metadata rebuild the images built from them", () => {
  const python = ["qdash-api", "qdash-workflow", "qdash-worker-base", "qdash-worker-base-py312", "qdash-worker-base-py313"];
  // README.md is the qdash distribution's long description, built into the images' wheel.
  for (const file of ["Dockerfile", "README.md", "hatch_build.py"]) {
    assert.deepEqual(select(file), { core: python, emulators: allEmulators }, file);
  }
});

test("the publishing machinery rebuilds every image", () => {
  for (const file of [
    ".github/workflows/publish-images.yml",
    ".github/scripts/image-release.mjs",
    ".github/scripts/image-catalog.json",
    ".dockerignore",
  ]) {
    assert.deepEqual(select(file), { core: allCore, emulators: allEmulators }, file);
  }
});

test("a UI change builds only the UI", () => {
  assert.deepEqual(select("ui/src/App.tsx"), { core: ["qdash-ui"], emulators: [] });
});

test("an emulator plugin change builds only that plugin's images", () => {
  assert.deepEqual(select("plugins/qdash-qibocal-emulator/src/qdash_qibocal_emulator/tasks.py"), {
    core: [],
    emulators: ["qdash-qibocal-emulator-api", "qdash-qibocal-emulator-worker"],
  });
  assert.deepEqual(select("plugins/qdash-tergite-emulator/Dockerfile"), {
    core: [],
    emulators: ["qdash-tergite-emulator-api", "qdash-tergite-emulator-worker"],
  });
  assert.deepEqual(select("plugins/qdash-qm/src/qdash_qm/backend/runtime.py"), {
    core: [],
    emulators: ["qdash-qm-api", "qdash-qm-worker"],
  });
});

test("only a plugin's build inputs rebuild its images, not its Compose overlay or tests", () => {
  for (const plugin of ["qdash-qm", "qdash-qibocal-emulator", "qdash-tergite-emulator"]) {
    for (const file of ["deploy/compose.yaml", "tests/test_plugin.py"]) {
      assert.deepEqual(select(`plugins/${plugin}/${file}`), { core: [], emulators: [] }, `${plugin}/${file}`);
    }
    const own = { core: [], emulators: [`${plugin}-api`, `${plugin}-worker`] };
    for (const file of ["Dockerfile", "Dockerfile.api", ".dockerignore", "pyproject.toml", "README.md", "src/pkg/tasks/t1.py"]) {
      assert.deepEqual(select(`plugins/${plugin}/${file}`), own, `${plugin}/${file}`);
    }
  }
  // Neither do the Compose files generated from the overlays.
  assert.deepEqual(select("deploy/compose.yaml", "deploy/compose.qm.yaml", "compose.yaml"), { core: [], emulators: [] });
});

test("a rebuilt base image rebuilds the emulator images that start FROM it", () => {
  const api = select("src/qdash/api/routers/flow.py");
  assert.ok(api.core.includes("qdash-api"));
  assert.ok(api.core.includes("qdash-worker-base-py312"));
  assert.deepEqual(api.emulators, allEmulators);
  // A Qubex plugin source change reaches the API and workflow images, not the worker bases.
  const qubex = select("plugins/qdash-qubex/src/qdash_qubex/adapter.py");
  assert.deepEqual(qubex.core, ["qdash-api", "qdash-workflow"]);
  assert.deepEqual(qubex.emulators, ["qdash-qibocal-emulator-api", "qdash-tergite-emulator-api", "qdash-qm-api"]);
});

test("an agent-runtime change builds only the images that copy it", () => {
  assert.deepEqual(select("agent-runtime/src/server.ts"), { core: ["qdash-agent-runtime"], emulators: [] });
  assert.deepEqual(select("agent-runtime/metric-runner/runner.ts"), {
    core: ["qdash-metric-runner"],
    emulators: [],
  });
  assert.deepEqual(select("agent-runtime/sandbox/daemon.ts"), {
    core: ["qdash-agent-runtime", "qdash-agent-sandbox"],
    emulators: [],
  });
});

test("an emulator builds FROM this run's base only when this run publishes it", () => {
  const selection = select("src/qdash/workflow/flow.py", "plugins/qdash-qibocal-emulator/README.md");
  const tags = (plan) =>
    Object.fromEntries(plan.emulator_builds.map(({ image }) => [image.name, image["base-tag"]]));
  const published = imagePlan(catalog, selection, { shouldPush: true, version: "1.2.3-beta.4" });
  assert.deepEqual(tags(published), {
    "qdash-qibocal-emulator-api": "1.2.3-beta.4",
    "qdash-qibocal-emulator-worker": "1.2.3-beta.4",
    "qdash-tergite-emulator-api": "1.2.3-beta.4",
    "qdash-tergite-emulator-worker": "1.2.3-beta.4",
    "qdash-qm-api": "1.2.3-beta.4",
    "qdash-qm-worker": "1.2.3-beta.4",
  });
  const onlyPlugin = imagePlan(catalog, select("plugins/qdash-qibocal-emulator/Dockerfile.api"), {
    shouldPush: true,
    version: "1.2.3-beta.4",
  });
  assert.equal(onlyPlugin.has_core, false);
  assert.deepEqual(onlyPlugin.core_builds, []);
  assert.deepEqual(tags(onlyPlugin), {
    "qdash-qibocal-emulator-api": "beta",
    "qdash-qibocal-emulator-worker": "beta",
  });
  const manual = imagePlan(catalog, selectImages(catalog, null), { shouldPush: false, version: "1.2.3-beta.4" });
  assert.ok(Object.values(tags(manual)).every((tag) => tag === "beta"));
});

test("the plan builds every architecture of an image, and the Tergite worker on amd64 only", () => {
  const plan = imagePlan(catalog, selectImages(catalog, null), { shouldPush: true, version: "1.2.3" });
  assert.equal(plan.core_builds.length, allCore.length * 2);
  assert.ok(plan.core_builds.every(({ image }) => !("paths" in image)));
  const arches = Object.fromEntries(plan.emulator_images.map(({ name, arches }) => [name, arches]));
  assert.deepEqual(arches, {
    "qdash-qibocal-emulator-api": ["amd64", "arm64"],
    "qdash-qibocal-emulator-worker": ["amd64", "arm64"],
    "qdash-tergite-emulator-api": ["amd64", "arm64"],
    "qdash-tergite-emulator-worker": ["amd64"],
    "qdash-qm-api": ["amd64", "arm64"],
    "qdash-qm-worker": ["amd64", "arm64"],
  });
  assert.deepEqual(
    plan.emulator_builds.map(({ image, platform }) => `${image.name}/${platform.platform}`).filter((entry) =>
      entry.startsWith("qdash-tergite-emulator-worker")),
    ["qdash-tergite-emulator-worker/linux/amd64"],
  );
});

// Push A built `built`; develop is now at `head`, whose commits after A change `newer`.
const version = "1.2.3-beta.4";
const full = ["beta", version, "sha-aaaaaaa"];
const own = [version, "sha-aaaaaaa"];
const promote = ({ images, head = sha, newer = [], ancestor = true, known = true, channel = "beta", v = version }) => {
  const lines = [];
  const tags = promotedImageTags({
    channel,
    version: v,
    sha: before,
    images,
    catalog,
    remote: { branchHead: (name) => (assert.equal(name, "develop"), head), stableTags: () => ["v1.2.3"] },
    history: {
      hasCommit: (commit) => (assert.equal(commit, head), known),
      isAncestor: (older, newer_) => (assert.deepEqual([older, newer_], [before, head]), ancestor),
      diff: (from, to) => (assert.deepEqual([from, to], [before, head]), newer),
    },
    log: (line) => lines.push(line),
  });
  return { tags, lines };
};
const apiAndDependents = ["qdash-api", "qdash-qibocal-emulator-api", "qdash-tergite-emulator-api", "qdash-qm-api"];

test("a build of develop's head moves beta for every image", () => {
  const { tags } = promote({ images: apiAndDependents, head: before });
  assert.deepEqual(tags, Object.fromEntries(apiAndDependents.map((image) => [image, full])));
});

test("a docs-only push after a core push leaves beta to the core build", () => {
  const images = [...select("src/qdash/api/routers/flow.py").core, ...allEmulators];
  const { tags } = promote({ images, newer: ["docs/src/content/docs/index.mdx"] });
  assert.deepEqual(tags, Object.fromEntries(images.map((image) => [image, full])));
});

test("a UI-only push after an API push leaves beta of the API images to the API build", () => {
  const a = promote({ images: apiAndDependents, newer: ["ui/src/App.tsx"] });
  assert.deepEqual(a.tags, Object.fromEntries(apiAndDependents.map((image) => [image, full])));
  // Push B, at develop's head, moves beta of the UI it rebuilt.
  assert.deepEqual(promote({ images: ["qdash-ui"], head: before }).tags, { "qdash-ui": full });
});

test("an API push after an API push keeps the older build off beta", () => {
  const { tags, lines } = promote({
    images: [...apiAndDependents, "qdash-ui", "qdash-qibocal-emulator-worker"],
    newer: ["src/qdash/api/routers/flow.py"],
  });
  for (const image of apiAndDependents) assert.deepEqual(tags[image], own, image);
  // The newer push rebuilds the worker bases too (src/qdash/**), and with them the emulator worker.
  assert.deepEqual(tags["qdash-qibocal-emulator-worker"], own);
  assert.deepEqual(tags["qdash-ui"], full);
  assert.match(lines.join("\n"), /Skipping the "beta" tag of qdash-api: develop at b{40} rebuilds it/);
});

test("a plugin push after a plugin push keeps only the older build of that plugin off beta", () => {
  const images = ["qdash-qibocal-emulator-api", "qdash-tergite-emulator-api"];
  const { tags } = promote({ images, newer: ["plugins/qdash-qibocal-emulator/README.md"] });
  assert.deepEqual(tags, { "qdash-qibocal-emulator-api": own, "qdash-tergite-emulator-api": full });
});

test("a change to the publishing machinery after a build keeps it off beta", () => {
  const { tags } = promote({ images: ["qdash-ui"], newer: [".github/workflows/publish-images.yml"] });
  assert.deepEqual(tags, { "qdash-ui": own });
});

test("a develop head that does not descend from the build moves no beta", () => {
  const images = ["qdash-ui", "qdash-api"];
  const expected = { "qdash-ui": own, "qdash-api": own };
  const forced = promote({ images, ancestor: false });
  assert.deepEqual(forced.tags, expected);
  assert.match(forced.lines.join("\n"), /does not descend from/);
  assert.deepEqual(promote({ images, known: false }).tags, expected);
  const gone = promotedImageTags({
    channel: "beta", version, sha: before, images, catalog,
    remote: { branchHead: () => null },
    history: { hasCommit: () => assert.fail("hasCommit called") },
    log: () => {},
  });
  assert.deepEqual(gone, expected);
});

test("a release decides latest for every image at once", () => {
  const images = ["qdash-ui", "qdash-qibocal-emulator-api"];
  const release = promote({ images, channel: "latest", v: "1.2.3" }).tags;
  const latest = ["1.2.3", "v1.2.3", "latest", "sha-aaaaaaa"];
  assert.deepEqual(release, { "qdash-ui": latest, "qdash-qibocal-emulator-api": latest });
});

const script = join(dirname(fileURLToPath(import.meta.url)), "image-selection.mjs");
// Git without the user's configuration, hooks, or signing.
const gitEnv = { PATH: process.env.PATH, GIT_CONFIG_GLOBAL: "/dev/null", GIT_CONFIG_NOSYSTEM: "1" };
const run = (cwd, ...args) =>
  execFileSync("git", ["-c", "user.name=test", "-c", "user.email=test@example.invalid", ...args], {
    cwd, env: gitEnv, encoding: "utf8",
  }).trim();

/** A develop checkout with an `origin`, and a commit function that pushes each commit. */
function repository() {
  const root = mkdtempSync(join(tmpdir(), "image-selection-"));
  const origin = join(root, "origin.git");
  const work = join(root, "work");
  run(root, "init", "--quiet", "--bare", "--initial-branch=develop", origin);
  run(root, "init", "--quiet", "--initial-branch=develop", work);
  run(work, "remote", "add", "origin", origin);
  const commit = (file) => {
    mkdirSync(dirname(join(work, file)), { recursive: true });
    writeFileSync(join(work, file), `${Math.random()}\n`);
    run(work, "add", file);
    run(work, "commit", "--quiet", "--no-verify", "-m", file);
    run(work, "push", "--quiet", "origin", "develop");
    return run(work, "rev-parse", "HEAD");
  };
  return { root, work, commit };
}

/** Run the CLI in `cwd` and parse the key=value lines it wrote to GITHUB_OUTPUT. */
function cli(cwd, args, env) {
  const output = join(cwd, "..", `output-${Math.random()}`);
  writeFileSync(output, "");
  const result = spawnSync(process.execPath, [script, ...args], {
    cwd, encoding: "utf8", env: { ...gitEnv, GITHUB_OUTPUT: output, ...env },
  });
  assert.equal(result.status, 0, result.stderr);
  const outputs = Object.fromEntries(readFileSync(output, "utf8").split("\n").filter(Boolean).map((line) => {
    const at = line.indexOf("=");
    return [line.slice(0, at), JSON.parse(line.slice(at + 1))];
  }));
  return outputs;
}

test("the plan CLI writes every output of a manual run", () => {
  const { root, work } = repository();
  try {
    const outputs = cli(work, [], { GITHUB_EVENT_NAME: "workflow_dispatch", SHOULD_PUSH: "false", VERSION: "1.2.3-beta.4" });
    assert.equal(outputs.has_core, true);
    assert.deepEqual(outputs.core_images, allCore);
    assert.deepEqual(outputs.emulator_images.map(({ name }) => name), allEmulators);
    assert.equal(outputs.core_builds.length, allCore.length * 2);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the plan CLI compares a develop push with the published revisions in git", () => {
  const { root, work, commit } = repository();
  try {
    const published = commit("README.md");
    const head = commit("plugins/qdash-qibocal-emulator/README.md");
    const outputs = cli(work, [], {
      GITHUB_EVENT_NAME: "push", GITHUB_REF: "refs/heads/develop", GITHUB_SHA: head,
      SHOULD_PUSH: "true", VERSION: "1.2.3-beta.4", PUBLISHED_REVISIONS: JSON.stringify(everyImage(published)),
    });
    assert.equal(outputs.has_core, false);
    assert.deepEqual(outputs.core_builds, []);
    assert.deepEqual(outputs.emulator_images.map(({ name }) => name),
      ["qdash-qibocal-emulator-api", "qdash-qibocal-emulator-worker"]);
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("the promote CLI moves beta per image against origin's develop", () => {
  const { root, work, commit } = repository();
  try {
    const built = commit("src/qdash/api/main.py");
    const env = { GITHUB_SHA: built, CHANNEL: "beta", VERSION: "1.2.3-beta.4" };
    const images = JSON.stringify(["qdash-ui", "qdash-api"]);
    const short = built.slice(0, 7);
    const full = ["beta", "1.2.3-beta.4", `sha-${short}`];
    assert.deepEqual(cli(work, ["--promote"], { ...env, IMAGES: images }).tags, {
      "qdash-ui": full, "qdash-api": full,
    });
    commit("src/qdash/api/routers/flow.py");
    // A newer develop commit rebuilds the API but not the UI; emulator entries are accepted too.
    const entries = JSON.stringify([{ name: "qdash-ui", arches: ["amd64"] }, { name: "qdash-api", arches: ["amd64"] }]);
    assert.deepEqual(cli(work, ["--promote"], { ...env, IMAGES: entries }).tags, {
      "qdash-ui": full, "qdash-api": full.slice(1),
    });
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

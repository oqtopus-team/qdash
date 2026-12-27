import assert from "node:assert/strict";
import { test } from "node:test";
import { qdashRelease } from "./client-release.mjs";
import { imageRelease, imageTags, promotedTags } from "./image-release.mjs";

const sha = "0123456789abcdef0123456789abcdef01234567";
const other = "f".repeat(40);
// The remote as imageRelease sees it: tag v1.9.21 on main at `sha`.
const remote = ({ tags = { "v1.9.21": sha }, branches = ["main", "develop"], main = [sha] } = {}) => ({
  tagCommit: (name) => tags[name] ?? null,
  branchExists: (name) => branches.includes(name),
  isAncestor: (commit, branch) => branch === "main" && main.includes(commit),
});
// A remote that must not be asked: only a tag push checks the tag.
const unused = {
  tagCommit: () => assert.fail("tagCommit called"),
  branchExists: () => assert.fail("branchExists called"),
  isAncestor: () => assert.fail("isAncestor called"),
};
const input = (overrides = {}) => ({
  tags: ["v1.9.9", "v1.9.20", "v1.9.21-beta.1"], ref: "refs/heads/develop", event: "push",
  build: "1271", sha, owner: "oqtopus-team", git: unused, ...overrides,
});
const stable = (overrides = {}) => input({
  tags: ["v1.9.20", "v1.9.21"], ref: "refs/tags/v1.9.21", git: remote(), ...overrides,
});

test("a develop push publishes the QDash beta by the package version rule", () => {
  assert.deepEqual(imageRelease(input()), {
    should_push: true,
    channel: "beta",
    version: "1.9.21-beta.1271",
    python_version: "1.9.21b1271",
    tags: ["beta", "1.9.21-beta.1271", "sha-0123456"],
    short_sha: "0123456",
    owner: "oqtopus-team",
  });
  assert.equal(imageRelease(input()).version, qdashRelease(input()).version);
  assert.equal(imageRelease(input()).python_version, qdashRelease(input()).python);
});

test("a QDash tag push publishes the release under the tags installations pin", () => {
  assert.deepEqual(imageRelease(stable()), {
    should_push: true,
    channel: "latest",
    version: "1.9.21",
    python_version: "1.9.21",
    tags: ["1.9.21", "v1.9.21", "latest", "sha-0123456"],
    short_sha: "0123456",
    owner: "oqtopus-team",
  });
});

test("pull requests and manual runs only build", () => {
  for (const overrides of [
    { event: "pull_request", ref: "refs/pull/12/merge" },
    { event: "workflow_dispatch", ref: "refs/heads/develop" },
    { event: "workflow_dispatch", ref: "refs/heads/feature/images" },
    // A manual run on a release tag does not ask the remote and publishes nothing.
    { event: "workflow_dispatch", ref: "refs/tags/v1.9.21", tags: ["v1.9.21"] },
    { event: "push", ref: "refs/heads/main" },
  ]) {
    const result = imageRelease(input(overrides));
    assert.equal(result.should_push, false, JSON.stringify(overrides));
    assert.equal(result.channel, "check");
    assert.deepEqual(result.tags, []);
  }
  assert.equal(imageRelease(input({ event: "pull_request", ref: "refs/pull/12/merge" })).version,
    "1.9.21-beta.1271");
  assert.equal(imageRelease(input({ event: "pull_request", ref: "refs/pull/12/merge" })).python_version,
    "1.9.21b1271");
});

test("a manual run on an older or non-stable tag validates instead of refusing", () => {
  const check = {
    should_push: false, channel: "check", version: "1.10.1-beta.1271", python_version: "1.10.1b1271", tags: [],
    short_sha: "0123456",
    owner: "oqtopus-team",
  };
  const tags = ["v1.9.21", "v1.10.0"];
  for (const ref of ["refs/tags/v1.9.21", "refs/tags/v1.2.3-rc.1", "refs/tags/v01.2.3", "refs/tags/pi-qdash/v0.1.0"]) {
    // The release-tag checks would refuse these: superseded, not stable, or not a QDash tag.
    assert.deepEqual(imageRelease(input({ event: "workflow_dispatch", ref, tags })), check, ref);
  }
  assert.deepEqual(imageRelease(input({ event: "pull_request", ref: "refs/tags/v1.2.3-rc.1", tags })), check);
  // A push of the same superseded tag still refuses.
  assert.throws(() => imageRelease(input({ ref: "refs/tags/v1.9.21", tags, git: remote() })), /superseded/);
});

test("invalid and superseded tags are refused", () => {
  for (const version of ["1.9.19", "1.9.21-beta.1", "01.9.21", "0.0.0"]) {
    assert.throws(() => imageRelease(stable({ ref: `refs/tags/v${version}` })), /Invalid or superseded/);
  }
  // A re-push of the newest release is still that release.
  assert.equal(imageRelease(stable()).channel, "latest");
});

test("a tag is trusted only on main, at the pushed commit, and without a shadowing branch", () => {
  assert.throws(() => imageRelease(stable({ git: remote({ branches: ["main", "v1.9.21"] }) })), /shadows tag v1\.9\.21/);
  assert.throws(() => imageRelease(stable({ git: remote({ tags: { "v1.9.21": other } }) })), /does not point/);
  assert.throws(() => imageRelease(stable({ git: remote({ tags: {} }) })), /does not point/);
  assert.throws(() => imageRelease(stable({ git: remote({ main: [] }) })), /not on main/);
});

test("the GHCR owner is lowercased and validated", () => {
  assert.equal(imageRelease(input({ owner: "OQTOPUS-Team" })).owner, "oqtopus-team");
  for (const owner of [undefined, "", "-team", "team-", "a--b", "own/er", "owner\nx"]) {
    assert.throws(() => imageRelease(input({ owner })), /owner/, String(owner));
  }
});

test("a commit SHA and a build number are required", () => {
  for (const bad of [undefined, "", "0123456", sha.toUpperCase(), `${sha}0`]) {
    assert.throws(() => imageRelease(input({ sha: bad })), /commit SHA/);
  }
  assert.throws(() => imageRelease(input({ build: "" })), /build number/);
});

// The remote right before the merge job tags the images.
const live = ({ tags = ["v1.9.20", "v1.9.21"], develop = sha } = {}) => ({
  stableTags: () => tags,
  branchHead: (name) => (name === "develop" ? develop : null),
});
const promote = (overrides = {}) => {
  const lines = [];
  const tags = promotedTags({
    channel: "latest", version: "1.9.21", sha, remote: live(), log: (line) => lines.push(line), ...overrides,
  });
  return { tags, lines };
};

test("the newest release and the develop head keep their moving tags", () => {
  assert.deepEqual(promote(), { tags: imageTags("latest", "1.9.21", "0123456"), lines: [] });
  assert.deepEqual(promote({ channel: "beta", version: "1.9.22-beta.1271" }).tags,
    ["beta", "1.9.22-beta.1271", "sha-0123456"]);
  // A tag not yet visible on the remote, and older or prerelease tags, do not supersede it.
  assert.equal(promote({ remote: live({ tags: ["v1.9.20", "v1.9.22-beta.1", "pi-qdash/v9.0.0"] }) }).tags.includes("latest"), true);
});

test("a release that a newer QDash tag supersedes keeps only its own tags", () => {
  const { tags, lines } = promote({ remote: live({ tags: ["v1.9.21", "v1.9.22"] }) });
  assert.deepEqual(tags, ["1.9.21", "v1.9.21", "sha-0123456"]);
  assert.match(lines.join("\n"), /Skipping the "latest" tag: QDash v1\.9\.22 is newer than v1\.9\.21/);
});

test("a develop build that a newer push supersedes keeps only its own tags", () => {
  const { tags, lines } = promote({ channel: "beta", version: "1.9.22-beta.1271", remote: live({ develop: other }) });
  assert.deepEqual(tags, ["1.9.22-beta.1271", "sha-0123456"]);
  assert.match(lines.join("\n"), /Skipping the "beta" tag: develop is at f{40}, not 0123456/);
  assert.deepEqual(promote({ channel: "beta", version: "1.9.22-beta.1271", remote: live({ develop: null }) }).tags,
    ["1.9.22-beta.1271", "sha-0123456"]);
});

test("promotion refuses what the plan could not have produced", () => {
  for (const overrides of [
    { channel: "check" },
    { channel: "latest", version: "1.9.22-beta.1271" },
    { channel: "beta", version: "1.9.21" },
    { channel: "latest", version: "1.9.21\nlatest" },
    { sha: "0123456" },
  ]) {
    assert.throws(() => promote(overrides), /Refusing image promotion/, JSON.stringify(overrides));
  }
});

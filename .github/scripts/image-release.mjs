import { execFileSync } from "node:child_process";
import { appendFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { latestStable, qdashRelease, remoteGit } from "./client-release.mjs";

const commitSha = /^[0-9a-f]{40}$/;
// GitHub user and organization names: letters, digits, and single inner hyphens.
const ownerName = /^[a-z0-9](?:-?[a-z0-9])*$/;
// Docker's image tag grammar.
const imageTag = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$/;
const stableVersion = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const betaVersion = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)-beta\.[1-9]\d*$/;

/**
 * The image tags of a channel. `latest` and `beta` move with each publication; the version
 * and `sha-<short>` tags name one build for good.
 */
export function imageTags(channel, version, shortSha) {
  const tags = {
    latest: [version, `v${version}`, "latest", `sha-${shortSha}`],
    beta: ["beta", version, `sha-${shortSha}`],
    check: [],
  }[channel];
  if (!tags) throw new Error(`Unknown image channel ${channel}`);
  for (const tag of tags) {
    if (!imageTag.test(tag)) throw new Error(`Refusing image release: invalid image tag ${tag}`);
  }
  return tags;
}

/**
 * Decide what publish-images.yml pushes to GHCR. The version follows the rule the npm and
 * PyPI packages use (qdashRelease), computed in this run from the tags in its checkout:
 * - a push to develop publishes the QDash beta: `beta`, `X.Y.Z-beta.N`, and `sha-<short>`;
 * - a push of a QDash tag vX.Y.Z publishes the release: `X.Y.Z` (the QDASH_VERSION a
 *   deploy/compose.yaml installation pins), `vX.Y.Z`, `latest`, and `sha-<short>`;
 * - anything else only builds: pull requests and manual runs on any ref, an older or
 *   non-stable tag included, never fail on the release-tag checks.
 * `python_version` spells the same version by PEP 440 (`X.Y.Z` or `X.Y.ZbN`), as the PyPI
 * packages do: the root Dockerfile builds the qdash, qdash-sdk, and qdash-plugin-sdk wheels of
 * the images with it (QDASH_VERSION).
 *
 * A tag is trusted only as publish-qdash-client.yml trusts it: the remote tag resolves to
 * the pushed commit, the commit is on main, and no branch shadows the tag. `git` answers
 * those questions about the remote, as remoteGit() does; it is used only for a tag push.
 * GHCR image names must be lowercase, so the owner is lowercased.
 */
export function imageRelease({ tags, ref, event, build, sha, owner, git }) {
  const fail = (reason) => { throw new Error(`Refusing image release: ${reason}`); };
  if (typeof sha !== "string" || !commitSha.test(sha)) fail("missing commit SHA");
  const registryOwner = String(owner ?? "").toLowerCase();
  if (!ownerName.test(registryOwner)) fail("missing or invalid repository owner");
  const shortSha = sha.slice(0, 7);
  if (event !== "push") {
    // Only a push publishes. A manual run or a pull request validates the build on any ref,
    // an older or non-stable tag included, so it never checks the ref as a release tag: an
    // empty ref names no tag, which gives the next QDash beta as the version label.
    const { version, python } = qdashRelease({ tags, ref: "", event, build });
    return {
      should_push: false, channel: "check", version, python_version: python, tags: [], short_sha: shortSha,
      owner: registryOwner,
    };
  }
  // On a QDash tag this throws unless the tag is stable and no later release supersedes it.
  const release = qdashRelease({ tags, ref, event, build });
  const { version, python } = release;

  let channel = "check";
  if (release.channel === "latest") {
    const name = ref.slice("refs/tags/".length);
    if (git.branchExists(name)) fail(`a branch shadows tag ${name}`);
    if (git.tagCommit(name) !== sha) fail(`tag ${name} does not point to the pushed commit`);
    if (!git.isAncestor(sha, "main")) fail(`tag ${name} is not on main`);
    channel = "latest";
  } else if (release.channel === "beta") {
    channel = "beta";
  }
  // A push to another branch only builds.

  return {
    should_push: channel !== "check",
    channel,
    version,
    python_version: python,
    tags: imageTags(channel, version, shortSha),
    short_sha: shortSha,
    owner: registryOwner,
  };
}

/**
 * The tags to publish now, decided right before the multi-arch images are tagged.
 *
 * Builds of different refs run side by side and can finish in any order, and a run can be
 * re-run later, so a planned `latest` or `beta` may already belong to a newer build. Read
 * the remote again: `latest` stays only while no newer QDash tag exists, and `beta` only
 * while develop still points to the commit. The version and `sha-<short>` tags are always
 * published. `remote` answers stableTags() (every vX.Y.Z tag name on the remote) and
 * branchHead(name) (the commit of refs/heads/<name>, or null).
 */
export function promotedTags({ channel, version, sha, remote, log = console.log }) {
  const fail = (reason) => { throw new Error(`Refusing image promotion: ${reason}`); };
  if (typeof sha !== "string" || !commitSha.test(sha)) fail("missing commit SHA");
  if (channel === "latest" && !stableVersion.test(version)) fail(`invalid release version ${version}`);
  else if (channel === "beta" && !betaVersion.test(version)) fail(`invalid beta version ${version}`);
  else if (channel !== "latest" && channel !== "beta") fail(`channel ${channel} publishes nothing`);

  const tags = imageTags(channel, version, sha.slice(0, 7));
  let superseded = "";
  if (channel === "latest") {
    const newest = latestStable([...remote.stableTags(), `v${version}`]);
    if (newest !== version) superseded = `QDash v${newest} is newer than v${version}`;
  } else {
    const head = remote.branchHead("develop");
    if (head !== sha) superseded = `develop is at ${head ?? "no commit"}, not ${sha}`;
  }
  if (!superseded) return tags;
  // The channel tag is the moving one: "latest" or "beta".
  const kept = tags.filter((tag) => tag !== channel);
  log(`Skipping the "${channel}" tag: ${superseded}; publishing ${kept.join(", ")}`);
  return kept;
}

/** Answer promotedTags' questions with the remote `origin` of the repository at `cwd`. */
export function remoteRefs(cwd = process.cwd()) {
  const lines = (...args) => execFileSync("git", ["ls-remote", ...args], {
    cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"],
  }).split("\n").filter(Boolean).map((line) => line.split("\t"));
  return {
    stableTags: () => [...new Set(lines("--tags", "origin", "refs/tags/v*")
      .map(([, ref]) => ref.replace(/^refs\/tags\//, "").replace(/\^\{\}$/, "")))],
    // ls-remote matches patterns against ref tails, so compare full names.
    branchHead: (name) => lines("origin", `refs/heads/${name}`)
      .find(([, ref]) => ref === `refs/heads/${name}`)?.[0] ?? null,
  };
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  let lines;
  if (process.argv[2] === "--promote") {
    // Usage: --promote, in the merge job, with CHANNEL and VERSION from the plan job.
    const tags = promotedTags({
      channel: process.env.CHANNEL,
      version: process.env.VERSION,
      sha: process.env.GITHUB_SHA,
      remote: remoteRefs(),
    });
    console.log(`Publishing tags: ${tags.join(", ")}`);
    // A JSON array for jq in the merge job.
    lines = [`tags=${JSON.stringify(tags)}`];
  } else {
    const run = (...args) => execFileSync("git", args, { encoding: "utf8" }).trim();
    const result = imageRelease({
      tags: run("tag", "--list", "v*").split("\n"),
      ref: process.env.GITHUB_REF ?? "",
      event: process.env.GITHUB_EVENT_NAME,
      build: run("rev-list", "--count", "--first-parent", "HEAD"),
      sha: process.env.GITHUB_SHA,
      owner: process.env.GITHUB_REPOSITORY_OWNER,
      git: remoteGit(),
    });
    console.log(JSON.stringify(result, null, 2));
    lines = [
      `should_push=${result.should_push}`,
      `channel=${result.channel}`,
      `version=${result.version}`,
      `python_version=${result.python_version}`,
      `short_sha=${result.short_sha}`,
      `owner=${result.owner}`,
    ];
  }
  if (process.env.GITHUB_OUTPUT) appendFileSync(process.env.GITHUB_OUTPUT, `${lines.join("\n")}\n`);
}

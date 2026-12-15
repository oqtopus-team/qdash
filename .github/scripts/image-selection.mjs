import { execFileSync } from "node:child_process";
import { appendFileSync, readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import { imageTags, promotedTags, remoteRefs } from "./image-release.mjs";

/**
 * Which container images a publish-images run builds. image-catalog.json lists every image with
 * the repository paths its Dockerfile copies. A develop push rebuilds an image when the commits
 * since the one its published `beta` was built from (the OCI revision annotation the merge jobs
 * stamp) change its paths, and an emulator image also when its base image's paths change or the
 * run rebuilds that base. Diffing from each image's own published revision, not from the push's
 * previous commit, keeps an image whose newer build is still pending, or failed, from being
 * skipped. An image with no published revision, or one develop does not descend from, is
 * rebuilt. A release tag, a manual run, or a change to the publishing machinery itself rebuilds
 * every image.
 */

const commitSha = /^[0-9a-f]{40}$/;

export const loadCatalog = (path = new URL("./image-catalog.json", import.meta.url)) =>
  JSON.parse(readFileSync(path, "utf8"));

/** A path glob: `**` matches across directories, `*` within one path segment. */
export function pathPattern(glob) {
  const source = glob
    .split(/(\*\*|\*)/)
    .map((part) => (part === "**" ? ".*" : part === "*" ? "[^/]*" : part.replace(/[.+?^${}()|[\]\\]/g, "\\$&")))
    .join("");
  return new RegExp(`^${source}$`);
}

const touches = (globs, files) => {
  const patterns = globs.map(pathPattern);
  return files.some((file) => patterns.some((pattern) => pattern.test(file)));
};

/**
 * What changed for a run, as selectImages takes it: null to rebuild every image, or each
 * image's changes since its published revision. `publishedRevisions` maps an image name to the
 * commit its published `beta` was built from; `git` answers isAncestor(older, newer) and
 * diff(from, to).
 */
export function changeSource({ event, ref, sha, publishedRevisions, git }) {
  if (event !== "push" || ref.startsWith("refs/tags/")) return null;
  if (typeof sha !== "string" || !commitSha.test(sha)) return null;
  return { head: sha, publishedRevisions, diffBetween: git.diff, isAncestor: git.isAncestor };
}

/**
 * For each image name, the files changed since its published revision, or null to rebuild it.
 * `changes` is null (rebuild everything), a flat list of changed files (the same for every
 * image), or changeSource's per-image source.
 */
function changesByImage(changes) {
  if (changes === null) return () => null;
  if (Array.isArray(changes)) return () => changes;
  const { head, publishedRevisions = {}, diffBetween, isAncestor } = changes;
  const diffs = new Map();
  return (name) => {
    const revision = publishedRevisions[name];
    if (typeof revision !== "string" || !commitSha.test(revision)) return null;
    if (!diffs.has(revision)) diffs.set(revision, isAncestor(revision, head) ? diffBetween(revision, head) : null);
    return diffs.get(revision);
  };
}

/** The names of the core and emulator images to build for `changes` (see changesByImage). */
export function selectImages(catalog, changes) {
  const changedFor = changesByImage(changes);
  const rebuilds = (name, paths) => {
    const files = changedFor(name);
    return files === null || touches([...catalog["rebuild-all"], ...paths], files);
  };
  const basePaths = Object.fromEntries(catalog.core.map((image) => [image.name, image.paths]));
  const core = catalog.core.filter((image) => rebuilds(image.name, image.paths)).map((image) => image.name);
  const emulators = catalog.emulators
    .filter((image) =>
      core.includes(image["base-image"])
      || rebuilds(image.name, [...image.paths, ...basePaths[image["base-image"]]]))
    .map((image) => image.name);
  return { core, emulators };
}

const withoutPaths = ({ paths: _paths, arches: _arches, ...image }) => image;

/**
 * The plan job's outputs for a selection. An emulator image builds FROM this run's version of
 * its base image when the run publishes that image, and from the published `beta` otherwise.
 */
export function imagePlan(catalog, selection, { shouldPush, version }) {
  const core = catalog.core.filter((image) => selection.core.includes(image.name));
  const emulators = catalog.emulators.filter((image) => selection.emulators.includes(image.name));
  const platforms = Object.values(catalog.platforms);
  const coreBuilds = core.flatMap((image) =>
    platforms.map((platform) => ({ image: withoutPaths(image), platform })),
  );
  const emulatorBuilds = emulators.flatMap((image) => {
    const baseTag = shouldPush && selection.core.includes(image["base-image"]) ? version : "beta";
    return image.arches.map((arch) => ({
      image: { ...withoutPaths(image), "base-tag": baseTag },
      platform: catalog.platforms[arch],
    }));
  });
  return {
    has_core: core.length > 0,
    core_builds: coreBuilds,
    core_images: core.map((image) => image.name),
    has_emulators: emulators.length > 0,
    emulator_builds: emulatorBuilds,
    emulator_images: emulators.map((image) => ({ name: image.name, arches: image.arches })),
  };
}

/**
 * The tags to publish now for each of `images`, decided in the merge job's per-channel queue.
 *
 * A develop push builds only the images it changed, so one image's newest build can come from
 * an older commit than develop's head: push A changes qdash-api, push B changes only docs, and
 * B rebuilds no API. `beta` therefore moves per image. With develop at the built commit, every
 * image gets it. With develop ahead, an image keeps it only when the commits after the built one
 * select no rebuild of it (the same selectImages rule, so a rebuilt base, a shared path, or the
 * publishing machinery counts as a rebuild); otherwise the newer run moves it. A develop head
 * that does not descend from the built commit, or that the checkout cannot reach, moves no
 * `beta`. A release keeps promotedTags' decision for all images. `history` answers
 * hasCommit(sha), isAncestor(older, newer), and diff(from, to).
 */
export function promotedImageTags({ channel, version, sha, images, catalog, remote, history, log = console.log }) {
  let head;
  const once = {
    ...remote,
    branchHead: (name) => {
      if (head === undefined) head = remote.branchHead(name);
      return head;
    },
  };
  // A develop head ahead of the build is decided per image below, not for the whole run.
  const decided = promotedTags({ channel, version, sha, remote: once, log: channel === "beta" ? () => {} : log });
  const full = imageTags(channel, version, sha.slice(0, 7));
  const kept = full.filter((tag) => tag !== channel);
  const all = (tags) => Object.fromEntries(images.map((image) => [image, tags]));
  if (channel !== "beta" || decided.includes(channel)) return all(decided);
  if (head === null || !history.hasCommit(head) || !history.isAncestor(sha, head)) {
    log(`Skipping the "beta" tag: develop is at ${head ?? "no commit"}, which does not descend from ${sha}`);
    return all(kept);
  }
  const newer = selectImages(catalog, history.diff(sha, head));
  const rebuilt = new Set([...newer.core, ...newer.emulators]);
  return Object.fromEntries(images.map((image) => {
    if (!rebuilt.has(image)) return [image, full];
    log(`Skipping the "beta" tag of ${image}: develop at ${head} rebuilds it`);
    return [image, kept];
  }));
}

/** Answer changeSource's and promotedImageTags' questions with the checkout at `cwd`. */
export function localGit(cwd = process.cwd()) {
  const git = (...args) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });
  return {
    isAncestor: (older, newer) => {
      try {
        git("merge-base", "--is-ancestor", older, newer);
        return true;
      } catch {
        return false;
      }
    },
    hasCommit: (sha) => {
      try {
        git("cat-file", "-e", `${sha}^{commit}`);
        return true;
      } catch {
        return false;
      }
    },
    diff: (from, to) => git("diff", "--name-only", "--no-renames", from, to).split("\n").filter(Boolean),
  };
}

/** Write step outputs to GITHUB_OUTPUT, or to stdout outside Actions. */
export function writeOutputs(outputs, path = process.env.GITHUB_OUTPUT) {
  const lines = Object.entries(outputs).map(([key, value]) => {
    const text = typeof value === "string" ? value : JSON.stringify(value);
    if (!text.includes("\n")) return `${key}=${text}`;
    const delimiter = `EOF_${key}_${Date.now()}`;
    return `${key}<<${delimiter}\n${text}\n${delimiter}`;
  });
  if (path) appendFileSync(path, `${lines.join("\n")}\n`);
  else console.log(lines.join("\n"));
}

const isMain = process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href;

if (isMain && process.argv[2] === "--promote") {
  // Usage: --promote, in a merge job, with CHANNEL, VERSION, and IMAGES (a JSON array of names).
  // Develop's commits are fetched first so its head can be compared with the built commit.
  if (process.env.CHANNEL === "beta") {
    execFileSync("git", ["fetch", "--no-tags", "origin", "+refs/heads/develop:refs/remotes/origin/develop"], {
      stdio: "inherit",
    });
  }
  const tags = promotedImageTags({
    channel: process.env.CHANNEL,
    version: process.env.VERSION,
    sha: process.env.GITHUB_SHA,
    // The plan's image names, or its emulator entries of name and architectures.
    images: JSON.parse(process.env.IMAGES).map((image) => (typeof image === "string" ? image : image.name)),
    catalog: loadCatalog(),
    remote: remoteRefs(),
    history: localGit(),
  });
  for (const [image, list] of Object.entries(tags)) console.log(`${image}: ${list.join(", ")}`);
  // A JSON object of tag arrays by image name, for jq in the merge job.
  writeOutputs({ tags });
} else if (isMain) {
  // Usage: in the plan job, after image-release.mjs, with SHOULD_PUSH and VERSION from it and
  // PUBLISHED_REVISIONS, the revision of each image's published beta.
  const catalog = loadCatalog();
  const changes = changeSource({
    event: process.env.GITHUB_EVENT_NAME,
    ref: process.env.GITHUB_REF ?? "",
    sha: process.env.GITHUB_SHA,
    publishedRevisions: JSON.parse(process.env.PUBLISHED_REVISIONS || "{}"),
    git: localGit(),
  });
  const selection = selectImages(catalog, changes);
  console.log(changes === null ? "Building every image" : `Comparing with the published revisions of ${changes.head}`);
  console.log(JSON.stringify(selection, null, 2));
  writeOutputs(imagePlan(catalog, selection, {
    shouldPush: process.env.SHOULD_PUSH === "true",
    version: process.env.VERSION,
  }));
}

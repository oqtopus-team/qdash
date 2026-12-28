/**
 * The compiled `qdash-mcp` executable, run from a copy in an empty directory: whatever it still
 * read from `node_modules` or the checkout would be missing or show up as a difference here.
 */
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, realpathSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, test } from "node:test";
import { fileURLToPath } from "node:url";

import { ResultSchema } from "@modelcontextprotocol/sdk/types.js";
import { setDefaultTimeout } from "bun:test";

import { loadSkillResources } from "../src/index.ts";
import { connect, fakeQDash, spawnServe, textOf } from "./serve-harness.mjs";

// Bun ignores a timeout given to `before`, whose build can take over 5 seconds.
setDefaultTimeout(120_000);

const BUILD = fileURLToPath(new URL("../scripts/build-binary.ts", import.meta.url));

let directory;
let binary;
let qdash;
let served;

before(async () => {
  directory = realpathSync(mkdtempSync(join(tmpdir(), "qdash-mcp-binary-")));
  binary = join(directory, "qdash-mcp");
  const build = spawnSync(process.execPath, [BUILD, "--version", "1.2.3", "--outfile", binary], {
    encoding: "utf8",
  });
  assert.equal(build.status, 0, build.stderr);
  // Neither file may configure the executable.
  writeFileSync(join(directory, ".env"), "QDASH_BASE_URL=http://127.0.0.1:1/planted\n");
  writeFileSync(join(directory, "bunfig.toml"), 'preload = ["./missing.ts"]\n');
  qdash = await fakeQDash();
  served = await spawnServe(binary, [], {
    cwd: directory,
    env: { HOME: directory, QDASH_BASE_URL: qdash.baseUrl },
  });
});

after(async () => {
  served?.child.kill("SIGKILL");
  await qdash?.close();
  if (directory) rmSync(directory, { recursive: true, force: true });
});

test("--version prints the baked version, and .env of the directory is not read", () => {
  const run = (...args) =>
    spawnSync(binary, args, { cwd: directory, env: { HOME: directory }, encoding: "utf8" });
  const version = run("--version");
  assert.deepEqual([version.status, version.stdout], [0, "1.2.3\n"]);
  const refused = run("serve");
  assert.equal(refused.status, 2);
  assert.match(refused.stderr, /QDASH_BASE_URL is required/);
});

test("it serves every skill of the source tree", async () => {
  assert.equal((await fetch(`${served.url}/health`)).status, 200);
  const client = await connect(served.url);
  const source = loadSkillResources();
  assert.ok(source.resources.length > 0);
  const skills = (await client.listResources()).resources.filter(({ uri }) =>
    uri.startsWith("qdash://skills/"),
  );
  assert.deepEqual(skills, source.resources);
  for (const { uri } of skills) {
    assert.deepEqual((await client.readResource({ uri })).contents, source.read(uri).contents);
  }
  const listed = await client.request({ method: "skills/list" }, ResultSchema);
  assert.deepEqual(listed.skills, source.skills);
  for (const skill of source.skills) {
    const params = { uri: skill.uri };
    const got = await client.request({ method: "skills/get", params }, ResultSchema);
    assert.deepEqual(got.skill, skill);
    for (const { uri } of skill.resources) {
      const read = await client.request(
        { method: "resources/read", params: { uri } },
        ResultSchema,
      );
      assert.deepEqual(read, source.read(uri), uri);
    }
  }
  await client.close();
});

test("qdash_search and qdash_execute work, scripts running in the embedded sandbox", async () => {
  const client = await connect(served.url);
  const found = await client.callTool({
    name: "qdash_search",
    arguments: { toolNames: ["qdash_list_chips"] },
  });
  assert.match(textOf(found), /## qdash_list_chips/);
  const executed = await client.callTool({
    name: "qdash_execute",
    arguments: {
      code: `const chips = await tools.qdash_list_chips({});
             return { data: JSON.stringify(chips), sum: [1, 2, 3].reduce((a, b) => a + b),
                      host: [typeof process, typeof Bun, typeof fetch] };`,
    },
  });
  assert.ok(!executed.isError, textOf(executed));
  const answer = JSON.parse(textOf(executed));
  assert.equal(answer.ok, true);
  assert.match(answer.result.data, /chip-7/);
  assert.equal(answer.result.sum, 6);
  assert.deepEqual(answer.result.host, ["undefined", "undefined", "undefined"]);
  await client.close();
});

test("SIGTERM stops it with status 0", async () => {
  served.child.kill("SIGTERM");
  assert.equal(await served.exited, 0, served.output());
});

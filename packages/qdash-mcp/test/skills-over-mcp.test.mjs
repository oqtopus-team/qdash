import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  chmodSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, relative, sep } from "node:path";
import { after, before, test } from "node:test";

import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { InMemoryTransport } from "@modelcontextprotocol/sdk/inMemory.js";
import * as z from "zod";

import { embeddedSkills } from "../src/embedded-skills.ts";
import {
  createQDashMcpHandler,
  createQDashStdioServer,
  loadSkillResources,
  piQdashSkillsDir,
  SKILLS_EXTENSION,
  skillResources,
} from "../src/index.ts";

const TOKEN = "token-alice";
const INVALID_PARAMS = -32602;
const RESOURCE_NOT_FOUND = -32002;
// Results are compared as sent: nothing is stripped or defaulted.
const RAW = z.looseObject({});
const RESULT_FIELDS = { resultType: "complete", ttlMs: 300_000, cacheScope: "private" };

let upstream;
const endpoints = {};
const servers = [];

const listen = async (server) => {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  servers.push(server);
  return `http://127.0.0.1:${server.address().port}`;
};

before(async () => {
  upstream = await listen(
    createServer((req, res) => {
      const known = req.headers.authorization === `Bearer ${TOKEN}`;
      res.writeHead(known ? 200 : 401, { "Content-Type": "application/json" });
      res.end(JSON.stringify(known ? { username: "alice" } : { detail: "Not authenticated" }));
    }),
  );
  for (const [name, enableWrites] of [
    ["stateless", false],
    ["sessions", true],
  ]) {
    const handler = createQDashMcpHandler({
      baseUrl: upstream,
      enableWrites,
      log: () => undefined,
    });
    endpoints[name] = await listen(createServer((req, res) => void handler.handle(req, res)));
  }
});

after(async () => {
  for (const server of servers) server.closeAllConnections();
  await Promise.all(servers.map((server) => new Promise((resolve) => server.close(resolve))));
});

/** Run `use` with a client of the remote endpoint `name`. */
async function withRemote(name, use) {
  const client = new Client({ name: "skills-test", version: "0.0.0" });
  await client.connect(
    new StreamableHTTPClientTransport(new URL(`${endpoints[name]}/mcp`), {
      requestInit: { headers: { Authorization: `Bearer ${TOKEN}` } },
    }),
  );
  try {
    await use(client);
  } finally {
    await client.close();
  }
}

/** Run `use` with an in-memory client of a server offering `skills`. */
async function withInMemory(skills, use) {
  const local = {
    connect: () => Promise.reject(new Error("skills need no QDash connection")),
    secrets: new Set(),
    source: "test",
  };
  const server = createQDashStdioServer(local, { skills });
  const client = new Client({ name: "skills-test", version: "0.0.0" });
  const [clientTransport, serverTransport] = InMemoryTransport.createLinkedPair();
  await Promise.all([server.connect(serverTransport), client.connect(clientTransport)]);
  try {
    await use(client);
  } finally {
    await client.close();
  }
}

const listSkills = (client, params) => client.request({ method: "skills/list", params }, RAW);
const readRaw = (client, uri) => client.request({ method: "resources/read", params: { uri } }, RAW);
const getSkill = (client, params) => client.request({ method: "skills/get", params }, RAW);

/** The index of custom skill files, with none left out. */
const indexed = (files) => skillResources({ files, incomplete: [] });

/** Every file of pi-qdash's skills, by path relative to the skills directory. */
function sourceFiles() {
  const root = piQdashSkillsDir();
  return readdirSync(root, { recursive: true })
    .map((path) => join(root, path))
    .filter((path) => statSync(path).isFile())
    .map((path) => relative(root, path).split(sep).join("/"));
}

/** Read every file `skills/list` names and check it against its digest and size. */
async function assertIntegrity(client) {
  const { skills } = await listSkills(client);
  for (const skill of skills) {
    const root = skill.uri.slice(0, -"SKILL.md".length);
    assert.equal(root, `skill://${skill.frontmatter.name}/`);
    const uris = skill.resources.map((resource) => resource.uri);
    assert.equal(uris.filter((uri) => uri === skill.uri).length, 1, skill.uri);
    assert.equal(new Set(uris).size, uris.length, skill.uri);
    for (const { uri, digest, size } of skill.resources) {
      assert.ok(uri.startsWith(root), uri);
      assert.match(digest, /^sha256:[0-9a-f]{64}$/, uri);
      const { contents, ...fields } = await readRaw(client, uri);
      assert.deepEqual(fields, RESULT_FIELDS, uri);
      assert.equal(contents.length, 1, uri);
      assert.equal(contents[0].uri, uri);
      assert.equal(contents[0].mimeType, "text/markdown", uri);
      const bytes = Buffer.from(contents[0].text, "utf8");
      assert.equal(bytes.length, size, uri);
      assert.equal(`sha256:${createHash("sha256").update(bytes).digest("hex")}`, digest, uri);
    }
  }
  return skills;
}

for (const endpoint of ["stateless", "sessions"]) {
  test(`remote (${endpoint}): research questions and review guidance reach the client`, async () => {
    await withRemote(endpoint, async (client) => {
      const read = async (uri) => (await client.readResource({ uri })).contents[0].text;
      assert.match(
        client.getInstructions(),
        /at most one unsolicited question or suggestion per session/,
      );
      assert.match(await read("qdash://skills/qdash"), /qdash-research-insights/);
      const uri = "skill://qdash-research-insights/SKILL.md";
      const { skill } = await getSkill(client, { uri });
      const guide = await read(uri);
      assert.equal(guide, await read("qdash://skills/qdash-research-insights"));
      assert.match(guide, /An answer is not consent to publish/);
      assert.match(guide, /count each root once per need/);
      const example = new URL("references/examples.md", uri).href;
      assert.ok(skill.resources.some((file) => file.uri === example));
      assert.match(await read(example), /three qualifying posts/);
    });
  });

  test(`remote (${endpoint}): knowledge suggestions lead to the guides and examples`, async () => {
    await withRemote(endpoint, async (client) => {
      const read = async (uri) => (await client.readResource({ uri })).contents[0].text;
      assert.match(client.getInstructions(), /proactively suggest one useful contribution/);
      const root = await read("qdash://skills/qdash");
      const { skills } = await listSkills(client);
      for (const name of ["qdash-knowledge-sharing", "qdash-knowledge-distillation"]) {
        assert.ok(root.includes(name));
        const entry = skills.find(({ frontmatter }) => frontmatter.name === name);
        assert.ok(entry);
        const { skill } = await getSkill(client, { uri: entry.uri });
        const guide = await read(skill.uri);
        assert.equal(guide, await read(`qdash://skills/${name}`));
        const path = "references/examples.md";
        assert.ok(guide.includes(`](${path})`));
        const example = new URL(path, skill.uri).href;
        assert.ok(skill.resources.some(({ uri }) => uri === example));
        assert.equal(await read(example), await read(`qdash://skills/${name}/${path}`));
        if (name === "qdash-knowledge-sharing") {
          assert.match(guide, /explicit agreement to the final content/);
          assert.match(guide, /unposted draft/);
        } else {
          assert.match(guide, /This skill only reads/);
          assert.doesNotMatch(guide, /qdash_(create|update|run|save)_/);
        }
      }
    });
  });

  test(`remote (${endpoint}): the extension is advertised and every pi-qdash skill file verifies`, async () => {
    await withRemote(endpoint, async (client) => {
      const capabilities = client.getServerCapabilities();
      assert.deepEqual(capabilities.extensions, { [SKILLS_EXTENSION]: {} });
      assert.ok(capabilities.tools && capabilities.resources && capabilities.prompts);

      const skills = await assertIntegrity(client);
      // Nothing is left out: a skill the index refused or a file it skipped would show here.
      assert.deepEqual(
        skills.flatMap(({ resources }) => resources.map(({ uri }) => uri)).sort(),
        sourceFiles()
          .map((path) => `skill://${path}`)
          .sort(),
      );
    });
  });
}

test("a remote client can follow the feedback skill from a workflow to its examples", async () => {
  await withRemote("sessions", async (client) => {
    const read = async (uri) => (await client.readResource({ uri })).contents[0].text;
    for (const name of [
      "qdash",
      "qdash-chip-bringup",
      "qdash-one-qubit-calibration",
      "qdash-two-qubit-calibration",
      "qdash-characterization",
      "qdash-timeseries-diagnosis",
      "qdash-metric-scripts",
    ]) {
      assert.match(await read(`skill://${name}/SKILL.md`), /`qdash-feedback`/, name);
    }
    const { skills } = await listSkills(client);
    const entry = skills.find(({ frontmatter }) => frontmatter.name === "qdash-feedback");
    assert.ok(entry);
    const { skill } = await getSkill(client, { uri: entry.uri });
    const guide = await read(skill.uri);
    assert.match(guide, /at most once per session/);
    assert.match(guide, /explicit consent[^.]+even in auto mode/);
    assert.equal(guide, await read("qdash://skills/qdash-feedback"));
    const example = "references/conversation-examples.md";
    assert.ok(guide.includes(`](${example})`));
    const uri = new URL(example, skill.uri).href;
    assert.ok(skill.resources.some((file) => file.uri === uri));
    assert.equal(await read(uri), await read(`qdash://skills/qdash-feedback/${example}`));
  });
});

test("skills/list returns the extension's fields and refuses any cursor", async () => {
  await withRemote("stateless", async (client) => {
    const result = await listSkills(client, {});
    assert.deepEqual(Object.keys(result).sort(), ["cacheScope", "resultType", "skills", "ttlMs"]);
    assert.equal(result.resultType, "complete");
    assert.equal(result.cacheScope, "private");
    assert.ok(Number.isInteger(result.ttlMs) && result.ttlMs >= 0);
    for (const skill of result.skills) {
      assert.deepEqual(Object.keys(skill).sort(), ["frontmatter", "resources", "uri"]);
      assert.ok(skill.frontmatter.description.length > 0, skill.uri);
    }
    const bringup = result.skills.find(
      ({ frontmatter }) => frontmatter.name === "qdash-chip-bringup",
    );
    assert.equal(bringup.frontmatter.license, "Apache-2.0");
    assert.deepEqual((await listSkills(client)).skills, result.skills);

    for (const cursor of ["", "next-secret", 1, null]) {
      await assert.rejects(listSkills(client, { cursor }), (error) => {
        assert.equal(error.code, INVALID_PARAMS);
        assert.doesNotMatch(error.message, /next-secret/);
        return true;
      });
    }
  });
});

test("skills/get returns the listed entry, and invalid params for anything else", async () => {
  await withRemote("stateless", async (client) => {
    const { skills } = await listSkills(client);
    for (const uri of ["skill://qdash/SKILL.md", "skill://qdash-metric-scripts/SKILL.md"]) {
      const { skill, ...rest } = await getSkill(client, { uri });
      assert.deepEqual(
        skill,
        skills.find((entry) => entry.uri === uri),
      );
      assert.deepEqual(rest, RESULT_FIELDS);
    }
    const { skill } = await getSkill(client, { uri: "skill://qdash-metric-scripts/SKILL.md" });
    assert.deepEqual(
      skill.resources.map(({ uri }) => uri),
      [
        "skill://qdash-metric-scripts/SKILL.md",
        "skill://qdash-metric-scripts/references/api.md",
        "skill://qdash-metric-scripts/references/templates.md",
      ],
    );

    for (const params of [
      undefined,
      {},
      { uri: null },
      { uri: 7 },
      { uri: ["skill://qdash/SKILL.md"] },
      { uri: "" },
      { uri: `skill://${TOKEN}/SKILL.md` },
      { uri: "skill://qdash" },
      { uri: "skill://qdash/" },
      { uri: "skill://qdash/../qdash/SKILL.md" },
      { uri: "skill://qdash-metric-scripts/references/api.md" },
      { uri: "qdash://skills/qdash" },
    ]) {
      await assert.rejects(getSkill(client, params), (error) => {
        assert.equal(error.code, INVALID_PARAMS, JSON.stringify(params));
        assert.match(error.message, /Skill not found$/);
        assert.ok(!error.message.includes(TOKEN));
        return true;
      });
    }
  });
});

test("qdash:// resources are listed and read as before; skill:// URIs outside the index are not found", async () => {
  await withRemote("stateless", async (client) => {
    const uris = (await client.listResources()).resources.map(({ uri }) => uri);
    assert.ok(!uris.some((uri) => uri.startsWith("skill://")));
    assert.deepEqual(
      uris.sort(),
      [
        "qdash://environment",
        "qdash://guide/tool-routing",
        ...sourceFiles().map((path) => `qdash://skills/${path.replace(/\/SKILL\.md$/, "")}`),
      ].sort(),
    );
    for (const path of ["qdash", "qdash-metric-scripts/references/api.md"]) {
      const file = path === "qdash" ? "qdash/SKILL.md" : path;
      const text = readFileSync(join(piQdashSkillsDir(), file), "utf8");
      assert.deepEqual(await readRaw(client, `qdash://skills/${path}`), {
        contents: [{ uri: `qdash://skills/${path}`, mimeType: "text/markdown", text }],
      });
      // The SDK client's own result schema accepts and keeps the extension's fields.
      const { contents, ...fields } = await client.readResource({ uri: `skill://${file}` });
      assert.equal(contents[0].text, text);
      assert.deepEqual(fields, RESULT_FIELDS);
    }
    for (const uri of [
      "skill://qdash",
      "skill://qdash/",
      "skill://qdash/missing.md",
      "skill://qdash/../../package.json",
      "skill://%2e%2e/package.json",
    ]) {
      await assert.rejects(client.readResource({ uri }), { code: INVALID_PARAMS }, uri);
    }
    for (const uri of ["qdash://skills/missing", "qdash://other", "file:///etc/passwd"]) {
      await assert.rejects(client.readResource({ uri }), { code: RESOURCE_NOT_FOUND }, uri);
    }
  });
});

test("the files a compiled binary embeds give the same skills as the skills directory", async () => {
  const embedded = skillResources(embeddedSkills());
  assert.deepEqual(embedded.skills, loadSkillResources().skills);
  await withInMemory(embedded, async (client) => {
    assert.ok((await assertIntegrity(client)).length >= 10);
  });
});

test("custom skills keep every front matter field and measure UTF-8 bytes", async () => {
  const main = [
    "---",
    "name: demo",
    'description: "量子ビット: a \\"demo\\""',
    "license: MIT",
    "metadata:",
    '  version: "1.0"',
    "  owner: team",
    "x-extension:",
    "  tags: [a, 1, 2.5, true, null]",
    "summary: >-",
    "  folded",
    "  text",
    "---",
    "# デモ",
    "",
  ].join("\r\n");
  const skills = indexed({
    "demo/references/units.md": "µs ≠ ms 🧪\n",
    "demo/SKILL.md": main,
    "demo/nested/SKILL.md": "---\nname: nested\ndescription: Supporting content\n---\n",
  });
  await withInMemory(skills, async (client) => {
    const [demo, ...others] = await assertIntegrity(client);
    assert.deepEqual(others, []);
    assert.deepEqual(demo.frontmatter, {
      name: "demo",
      description: '量子ビット: a "demo"',
      license: "MIT",
      metadata: { version: "1.0", owner: "team" },
      "x-extension": { tags: ["a", 1, 2.5, true, null] },
      summary: "folded text",
    });
    assert.equal(demo.resources[0].uri, demo.uri);
    assert.equal(demo.resources[0].size, Buffer.byteLength(main, "utf8"));
    assert.ok(demo.resources[0].size > main.length);
    assert.equal(demo.resources.length, 3);
  });
});

/** The names `skills/list` would return for one skill `demo` with these front matter lines. */
const listed = (...lines) =>
  indexed({
    "demo/SKILL.md": ["---", ...lines, "---", "# Title", ""].join("\n"),
  }).skills.map(({ frontmatter }) => frontmatter.name);
const DEMO = ["name: demo", "description: A demo"];

test("front matter that JSON would alter is refused, not altered", () => {
  assert.deepEqual(listed(...DEMO), ["demo"]);
  for (const value of [
    ".inf",
    "-.inf",
    ".NaN",
    "1e999",
    "-0.0",
    "9007199254740993",
    "!!timestamp 2026-01-01",
    "!custom x",
    "&loop [*loop]",
    "*missing",
  ]) {
    assert.deepEqual(listed(...DEMO, `x-value: ${value}`), [], value);
    assert.deepEqual(listed(...DEMO, "x-value:", "  deep:", `    - ${value}`), [], value);
  }
});

test("front matter with a mapping key that is not a string is refused", () => {
  assert.deepEqual(listed(...DEMO, 'x-value: {"1": a, "true": b, "null": c}'), ["demo"]);
  for (const map of [
    '{1: first, "1": second}',
    "{1: first}",
    "{1.5: x}",
    "{true: yes}",
    "{null: x}",
    "{? [a, b] : x}",
    "{? {a: b} : x}",
    "{&key a: b, *key : c}",
  ]) {
    for (const lines of [
      [`metadata: ${map}`],
      [`x-value: ${map}`],
      ["x-value:", `  - deep: ${map}`],
    ]) {
      assert.deepEqual(listed(...DEMO, ...lines), [], lines.join("\n"));
    }
  }
  assert.deepEqual(listed(...DEMO, "1: x"), []);
});

test("front matter ends at its first closing delimiter", () => {
  const body = [...DEMO, "---", "# Title", ""].join("\n");
  for (const text of [`---\n---\n${body}`, `---\r\n---\r\n${body}`, `---\n\n---\n${body}`]) {
    assert.deepEqual(indexed({ "demo/SKILL.md": text }).skills, [], JSON.stringify(text));
  }
  const [skill] = indexed({ "demo/SKILL.md": `---\n${body}\nname: other\n---\n` }).skills;
  assert.deepEqual(skill.frontmatter, { name: "demo", description: "A demo" });
});

test("front matter must follow the Agent Skills specification", () => {
  const description = (length) => ["name: demo", `description: ${"量".repeat(length)}`];
  assert.deepEqual(listed(...description(1024)), ["demo"]);
  assert.deepEqual(listed(...DEMO, `compatibility: ${"x".repeat(500)}`), ["demo"]);
  assert.deepEqual(listed(...DEMO, "metadata: {}"), ["demo"]);
  assert.deepEqual(listed(...DEMO, "license: MIT", "allowed-tools: Bash(git:*) Read"), ["demo"]);
  for (const lines of [
    description(1025),
    ["name: demo", 'description: ""'],
    ["name: demo", "description: 1"],
    [...DEMO, "name: demo"],
    [...DEMO, '"name": demo'],
    [...DEMO, "x-value: {a: 1, a: 2}"],
    [...DEMO, `compatibility: ${"x".repeat(501)}`],
    [...DEMO, 'compatibility: ""'],
    [...DEMO, "compatibility: [bun]"],
    [...DEMO, "license: false"],
    [...DEMO, 'license: ""'],
    [...DEMO, 'license: " "'],
    [...DEMO, "license:"],
    [...DEMO, "allowed-tools: [Bash, Read]"],
    [...DEMO, 'allowed-tools: ""'],
    [...DEMO, "metadata: text"],
    [...DEMO, "metadata: [a]"],
    [...DEMO, "metadata:"],
    [...DEMO, "metadata: {version: 1.0}"],
    [...DEMO, "metadata: {tags: [a]}"],
  ]) {
    assert.deepEqual(listed(...lines), [], lines.join("\n").slice(0, 80));
  }
});

test("a custom skill with a path that is not canonical is not published", () => {
  const main = ["---", ...DEMO, "---", ""].join("\n");
  for (const path of [
    "../other/notes.md",
    "references/../notes.md",
    "./notes.md",
    "references//notes.md",
    "references/",
    "%2e%2e/notes.md",
    "notes.md?raw",
    "notes.md#top",
    "references\\notes.md",
    "my notes.md",
  ]) {
    const skills = indexed({ "demo/SKILL.md": main, [`demo/${path}`]: "notes" });
    assert.deepEqual(skills.skills, [], path);
    assert.equal(skills.read("skill://demo/SKILL.md"), undefined, path);
    assert.equal(skills.read(`skill://demo/${path}`), undefined, path);
    assert.equal(skills.read("qdash://skills/demo").contents[0].text, main, path);
  }
});

test("a skill directory with a file that is not loaded is a qdash:// resource only", () => {
  const root = mkdtempSync(join(tmpdir(), "qdash-mcp-incomplete-"));
  const write = (path, text) => {
    mkdirSync(dirname(join(root, path)), { recursive: true });
    writeFileSync(join(root, path), text);
  };
  const main = (name) => `---\nname: ${name}\ndescription: A skill\n---\n`;
  try {
    const extras = {
      script: ["scripts/run.py", "print()"],
      oversized: ["large.md", "x".repeat(512 * 1024 + 1)],
      deep: ["a/b/c/d/e/deep.md", "deep"],
      hidden: [".hidden.md", "hidden"],
      named: ["my notes.md", "notes"],
    };
    for (const [name, [path, text]] of Object.entries(extras)) {
      write(`${name}/SKILL.md`, main(name));
      write(`${name}/${path}`, text);
    }
    write("linked/SKILL.md", main("linked"));
    symlinkSync(join(root, "script", "SKILL.md"), join(root, "linked", "link.md"));
    write("complete/SKILL.md", main("complete"));
    write("complete/references/notes.md", "notes");
    write("loose.txt", "belongs to no skill");

    const skills = loadSkillResources(root);
    assert.deepEqual(
      skills.skills.map(({ uri }) => uri),
      ["skill://complete/SKILL.md"],
    );
    for (const name of [...Object.keys(extras), "linked"]) {
      assert.equal(skills.read(`skill://${name}/SKILL.md`), undefined, name);
      assert.equal(skills.read(`qdash://skills/${name}`).contents[0].text, main(name), name);
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

test("an unreadable directory below the depth limit leaves its skill a qdash:// resource only", () => {
  const root = mkdtempSync(join(tmpdir(), "qdash-mcp-unreadable-"));
  const unreadable = join(root, "demo", "a", "b", "c", "d");
  const main = ["---", ...DEMO, "---", ""].join("\n");
  mkdirSync(unreadable, { recursive: true });
  writeFileSync(join(root, "demo", "SKILL.md"), main);
  try {
    chmodSync(unreadable, 0o000);
    const skills = loadSkillResources(root);
    assert.equal(skills.read("qdash://skills/demo").contents[0].text, main);
    assert.deepEqual(skills.skills, []);
    assert.equal(skills.read("skill://demo/SKILL.md"), undefined);
  } finally {
    chmodSync(unreadable, 0o700);
    rmSync(root, { recursive: true, force: true });
  }
});

test("a directory the extension does not allow as a skill stays a qdash:// resource only", async () => {
  const files = {
    "no-front-matter/SKILL.md": "# Title\n",
    "broken-yaml/SKILL.md": "---\nname: broken-yaml\ndescription: [open\n---\n",
    "no-description/SKILL.md": "---\nname: no-description\n---\n",
    "renamed/SKILL.md": "---\nname: other\ndescription: Another name\n---\n",
    "Bad_Name/SKILL.md": "---\nname: Bad_Name\ndescription: Not a skill name\n---\n",
    "no-main/notes.md": "notes",
  };
  await withInMemory(indexed(files), async (client) => {
    assert.deepEqual((await listSkills(client)).skills, []);
    for (const path of Object.keys(files)) {
      await assert.rejects(client.readResource({ uri: `skill://${path}` }), {
        code: INVALID_PARAMS,
      });
      const uri = `qdash://skills/${path.replace(/\/SKILL\.md$/, "")}`;
      assert.equal((await client.readResource({ uri })).contents[0].text, files[path], uri);
    }
  });
});

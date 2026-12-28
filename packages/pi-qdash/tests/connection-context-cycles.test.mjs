import assert from "node:assert/strict";
import { existsSync, readdirSync, readFileSync } from "node:fs";
import { dirname, join, relative, resolve, sep } from "node:path";
import test, { after } from "node:test";
import { fileURLToPath } from "node:url";

import * as ts from "typescript/ast";
import { API } from "typescript/sync";

const extensionsDir = fileURLToPath(new URL("../extensions/", import.meta.url));
const guardedDirs = ["lib/connection", "lib/context"].map((dir) => join(extensionsDir, dir));

const api = new API();
after(() => api.close());

// Type-only imports count too: they keep the modules coupled even though they vanish at run time.
function staticSpecifiers(file) {
  const parsed = api.createSourceFile(file, readFileSync(file, "utf8"), { scriptKind: ts.ScriptKind.TS });
  // The syntax tree is held in this process; only the native copy is released.
  parsed.dispose();
  const specifiers = [];
  for (const statement of parsed.sourceFile.statements) {
    if (
      (ts.isImportDeclaration(statement) || ts.isExportDeclaration(statement)) &&
      statement.moduleSpecifier &&
      ts.isStringLiteral(statement.moduleSpecifier)
    ) {
      specifiers.push(statement.moduleSpecifier.text);
    }
  }
  return specifiers;
}

function resolveRelative(from, specifier) {
  if (!specifier.startsWith(".")) return undefined;
  const target = resolve(dirname(from), specifier.replace(/\.js$/, ".ts"));
  if (!target.startsWith(extensionsDir) || !existsSync(target)) return undefined;
  return target;
}

function tsFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return tsFiles(path);
    return entry.name.endsWith(".ts") ? [path] : [];
  });
}

/** The import graph reachable from `roots`, following relative imports anywhere under `extensions/`. */
function importGraph(roots) {
  const graph = new Map();
  const pending = [...roots];
  while (pending.length > 0) {
    const file = pending.pop();
    if (graph.has(file)) continue;
    const targets = [
      ...new Set(
        staticSpecifiers(file)
          .map((s) => resolveRelative(file, s))
          .filter(Boolean),
      ),
    ];
    graph.set(file, targets);
    pending.push(...targets);
  }
  return graph;
}

/** Strongly connected components with more than one module, or a module importing itself (Tarjan). */
function findCycles(graph) {
  let index = 0;
  const indices = new Map();
  const lowlinks = new Map();
  const onStack = new Set();
  const stack = [];
  const cycles = [];

  function visit(node) {
    indices.set(node, index);
    lowlinks.set(node, index);
    index += 1;
    stack.push(node);
    onStack.add(node);
    for (const next of graph.get(node) ?? []) {
      if (!indices.has(next)) {
        visit(next);
        lowlinks.set(node, Math.min(lowlinks.get(node), lowlinks.get(next)));
      } else if (onStack.has(next)) {
        lowlinks.set(node, Math.min(lowlinks.get(node), indices.get(next)));
      }
    }
    if (lowlinks.get(node) !== indices.get(node)) return;
    const component = [];
    let member;
    do {
      member = stack.pop();
      onStack.delete(member);
      component.push(member);
    } while (member !== node);
    if (component.length > 1 || (graph.get(node) ?? []).includes(node)) cycles.push(component.sort());
  }

  for (const node of graph.keys()) if (!indices.has(node)) visit(node);
  return cycles;
}

test("findCycles detects direct, transitive, and self-import cycles", () => {
  const graph = new Map([
    ["a", ["b"]],
    ["b", ["c"]],
    ["c", ["a", "d"]],
    ["d", []],
    ["e", ["e"]],
  ]);
  assert.deepEqual(findCycles(graph), [["a", "b", "c"], ["e"]]);
  assert.deepEqual(
    findCycles(
      new Map([
        ["a", ["b"]],
        ["b", []],
      ]),
    ),
    [],
  );
});

test("staticSpecifiers reads value, type-only, and re-export specifiers", () => {
  const file = join(guardedDirs[0], "connection-scope.ts");
  const specifiers = staticSpecifiers(file);
  assert.ok(specifiers.includes("../context/context-state.js"));
  assert.ok(specifiers.includes("./request-signal.js"));
});

test("connection and context modules have no circular static imports", () => {
  const roots = guardedDirs.flatMap(tsFiles);
  assert.ok(roots.length > 0, "no modules found under the guarded directories");
  const graph = importGraph(roots);
  const guarded = (file) => guardedDirs.some((dir) => file.startsWith(dir + sep));
  const cycles = findCycles(graph)
    .filter((component) => component.some(guarded))
    .map((component) => component.map((file) => relative(extensionsDir, file)));
  assert.deepEqual(cycles, []);
});

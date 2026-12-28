import type { SourceFile } from "typescript/ast";
import { API, ScriptKind } from "typescript/sync";
import { afterAll } from "vite-plus/test";

let api: API | undefined;

// The API owns a native compiler process, so one is shared by a test file and closed after it.
afterAll(() => {
  api?.close();
  api = undefined;
});

/** Parses TSX source text without resolving its imports or types. */
export function parseTsx(file: string, source: string): SourceFile {
  api ??= new API();
  const parsed = api.createSourceFile(file, source, { scriptKind: ScriptKind.TSX });
  // The syntax tree is held in this process; only the native copy is released.
  parsed.dispose();
  return parsed.sourceFile;
}

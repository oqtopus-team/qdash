import { Editor, loader } from "@monaco-editor/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

const mocks = vi.hoisted(() => ({
  editorApi: { create: () => undefined },
  EditorWorker: class EditorWorker {},
  JsonWorker: class JsonWorker {},
}));

// Monaco itself needs a real browser; the loader stays real.
vi.mock("monaco-editor/editor", () => ({ editor: mocks.editorApi }));
vi.mock("monaco-editor/features/register.all", () => ({}));
vi.mock("monaco-editor/languages/definitions/register.all", () => ({}));
vi.mock("monaco-editor/languages/features/json/register", () => ({}));
vi.mock("monaco-editor/editor/editor.worker?worker", () => ({ default: mocks.EditorWorker }));
vi.mock("monaco-editor/languages/features/json/json.worker?worker", () => ({
  default: mocks.JsonWorker,
}));

describe("MonacoEditor", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    vi.resetModules();
  });

  it("gives the loader the bundled Monaco instead of the CDN script", async () => {
    const config = vi.spyOn(loader, "config");

    const { MonacoEditor } = await import("../MonacoEditor");

    expect(MonacoEditor).toBe(Editor);
    expect(config).toHaveBeenCalledExactlyOnceWith({
      monaco: expect.objectContaining({ editor: mocks.editorApi }),
    });
    const monaco = await loader.init();
    expect(monaco.editor).toBe(mocks.editorApi);
    expect(document.querySelector("script")).toBeNull();
  });

  it("starts the bundled worker for each language", async () => {
    await import("../MonacoEditor");

    const getWorker = self.MonacoEnvironment?.getWorker;

    expect(getWorker?.("workerMain.js", "json")).toBeInstanceOf(mocks.JsonWorker);
    expect(getWorker?.("workerMain.js", "editorWorkerService")).toBeInstanceOf(mocks.EditorWorker);
  });
});

import { loader } from "@monaco-editor/react";
import * as monaco from "monaco-editor/editor";
import EditorWorker from "monaco-editor/editor/editor.worker?worker";
import "monaco-editor/features/register.all";
import "monaco-editor/languages/definitions/register.all";
import "monaco-editor/languages/features/json/register";
import JsonWorker from "monaco-editor/languages/features/json/json.worker?worker";

// Monaco and its workers ship with the app, so editors work in networks without internet
// access. JSON is the only language with its own worker; the CSS, HTML, and TypeScript language
// services are left out because no QDash editor opens those files.
self.MonacoEnvironment = {
  getWorker: (_moduleId, label) => (label === "json" ? new JsonWorker() : new EditorWorker()),
};

// Without a local instance, @monaco-editor/loader downloads Monaco from the jsDelivr CDN.
loader.config({ monaco });

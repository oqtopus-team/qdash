import "@/lib/monacoSetup";

/**
 * The Monaco code editor, served from the app's own bundle. Load it through `lazyComponent`: a
 * static import would pull Monaco into the importing page's chunk.
 */
export { Editor as MonacoEditor } from "@monaco-editor/react";

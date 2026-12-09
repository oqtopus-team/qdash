import { lazyComponent } from "@/lib/lazyComponent";

/** Client-only block editor shared by the thread body, reply edits, and the reply composer. */
export const ForumBlockEditor = lazyComponent(async () => ({
  default: (await import("../ForumBlockEditor")).ForumBlockEditor,
}));

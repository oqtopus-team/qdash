import dynamic from "next/dynamic";

/** Client-only block editor shared by the thread body, reply edits, and the reply composer. */
export const ForumBlockEditor = dynamic(
  () => import("../ForumBlockEditor").then((m) => ({ default: m.ForumBlockEditor })),
  { ssr: false },
);

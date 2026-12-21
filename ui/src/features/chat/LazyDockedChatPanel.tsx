import { lazyComponent } from "@/lib/lazyComponent";

// The chat UI (markdown, KaTeX, diff viewers, charts, the composer) loads the first time a
// docked chat opens, so pages that only offer the chat never download it up front.
export const LazyDockedChatPanel = lazyComponent(
  async () => ({
    default: (await import("@/features/chat/DockedChatPanel")).DockedChatPanel,
  }),
  <DockedChatPanelLoading />,
);

function DockedChatPanelLoading() {
  return (
    <div className="flex h-full items-center justify-center">
      <span className="loading loading-spinner loading-md" aria-label="Loading chat" />
    </div>
  );
}

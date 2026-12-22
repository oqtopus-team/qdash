import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";
import { ArrowLeft, X } from "lucide-react";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/Dialog";
import { ChatUiBlock } from "@/features/chat/ChatUiBlock";
import { uiBlockAt } from "@/lib/agentChat/chatBlocks";
import type { ChatMessage } from "@/types/agentChat";

/**
 * The block the panel shows: where it sits in the conversation, not a copy of it.
 * `uiJson` is the serialized payload it was opened from, so a block replaced at the
 * same place (an edit or a regenerated answer) does not pass for the original, while
 * a change elsewhere in the message (rating the answer) keeps it pinned.
 */
interface ArtifactSelection {
  session: string | undefined;
  messageIndex: number;
  blockIndex: number;
  uiJson: string;
}

export interface ChatArtifact {
  messageIndex: number;
  blockIndex: number;
  /** The stored `render_ui` payload, resolved from the message on every render. */
  ui: unknown;
}

/** The element that has focus outside the artifact views, or null when there is none. */
function focusedOpener(): HTMLElement | null {
  const active = document.activeElement;
  if (!(active instanceof HTMLElement) || active === document.body) return null;
  // `data-chat-artifact` marks the side panel and the dialog.
  return active.closest("[data-chat-artifact]") ? null : active;
}

/** Returns focus to the opener without scrolling the conversation, or calls the fallback. */
function restoreFocus(opener: RefObject<HTMLElement | null>, fallback?: () => void) {
  const element = opener.current;
  if (element?.isConnected) element.focus({ preventScroll: true });
  else fallback?.();
}

/**
 * Conversation-local selection of one `render_ui` block for the artifact panel.
 * The selection clears when the chat switches or the block it points at is gone.
 * `opener` is the control that opened it, kept here rather than in a view so the
 * side panel and the dialog share it when the layout switches between them.
 */
export function useChatArtifact(sessionId: string | undefined, messages: ChatMessage[]) {
  const [selection, setSelection] = useState<ArtifactSelection | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const content = selection ? messages[selection.messageIndex]?.content : undefined;
  const blockIndex = selection?.blockIndex;
  const ui = useMemo(
    () =>
      content === undefined || blockIndex === undefined ? null : uiBlockAt(content, blockIndex),
    [content, blockIndex],
  );
  const uiJson = useMemo(() => (ui === null ? null : JSON.stringify(ui)), [ui]);
  const valid =
    selection !== null &&
    selection.session === sessionId &&
    uiJson !== null &&
    uiJson === selection.uiJson;
  // Adjusting state while rendering: the stale selection never reaches the screen.
  if (selection && !valid) setSelection(null);

  const toggle = useCallback(
    (messageIndex: number, index: number) => {
      const message = messages[messageIndex];
      const opened = message ? uiBlockAt(message.content, index) : null;
      if (opened === null) return;
      const openedJson = JSON.stringify(opened);
      // A switch made without moving focus (a mouse click in Safari) keeps the first opener.
      opener.current = focusedOpener() ?? (selection ? opener.current : null);
      setSelection((current) =>
        current &&
        current.session === sessionId &&
        current.messageIndex === messageIndex &&
        current.blockIndex === index
          ? null
          : { session: sessionId, messageIndex, blockIndex: index, uiJson: openedJson },
      );
    },
    [messages, selection, sessionId],
  );
  const close = useCallback(() => setSelection(null), []);

  const selected: ChatArtifact | null =
    valid && selection
      ? { messageIndex: selection.messageIndex, blockIndex: selection.blockIndex, ui }
      : null;
  return { selected, toggle, close, opener };
}

const TITLE = "Pinned view";
const DESCRIPTION = "As saved with the answer. It does not refresh or ask the agent again.";

function ArtifactBody({ artifact }: { artifact: ChatArtifact }) {
  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-4 pb-4">
      {/* Keyed, so a block that failed to render does not leave the next one on its fallback. */}
      <ChatUiBlock key={`${artifact.messageIndex}:${artifact.blockIndex}`} ui={artifact.ui} />
    </div>
  );
}

/** The artifact beside the conversation on a wide screen; resizable by its parent group. */
export function ChatArtifactSidePanel({
  artifact,
  opener,
  onClose,
  onRestoreFocusFallback,
}: {
  artifact: ChatArtifact;
  /** The control that opened the artifact; it gets focus back when the panel closes. */
  opener: RefObject<HTMLElement | null>;
  onClose: () => void;
  /** Takes focus on close when the element that opened the panel is gone. */
  onRestoreFocusFallback?: () => void;
}) {
  const id = useId();
  const headingRef = useRef<HTMLHeadingElement>(null);
  // Opening a block, or switching to another, takes the reader to it.
  useEffect(() => {
    headingRef.current?.focus();
  }, [artifact.messageIndex, artifact.blockIndex]);
  const close = () => {
    restoreFocus(opener, onRestoreFocusFallback);
    onClose();
  };
  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key !== "Escape" || event.nativeEvent.isComposing) return;
    // Handled here, so the chat's own Escape does not also stop a streaming answer.
    event.preventDefault();
    close();
  };
  return (
    <section
      data-chat-artifact=""
      aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-description`}
      className="flex h-full min-h-0 flex-col border-l border-base-content/10 bg-base-100"
      onKeyDown={onKeyDown}
    >
      <header className="flex shrink-0 items-start gap-2 px-4 pt-3 pb-2">
        <div className="min-w-0 flex-1">
          <h2
            ref={headingRef}
            id={`${id}-title`}
            tabIndex={-1}
            className="text-sm font-medium outline-none"
          >
            {TITLE}
          </h2>
          <p id={`${id}-description`} className="text-xs text-base-content/60">
            {DESCRIPTION}
          </p>
        </div>
        <button
          type="button"
          onClick={close}
          className="btn btn-ghost btn-sm btn-square"
          aria-label="Close pinned view"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </header>
      <ArtifactBody artifact={artifact} />
    </section>
  );
}

/** The artifact on a narrow screen: full screen over the chat, with a way back. */
export function ChatArtifactDialog({
  artifact,
  opener,
  onClose,
  onRestoreFocusFallback,
}: {
  artifact: ChatArtifact;
  /** The control that opened the artifact; the dialog has no Radix trigger to return to. */
  opener: RefObject<HTMLElement | null>;
  onClose: () => void;
  /** Takes focus on close when the element that opened the dialog is gone. */
  onRestoreFocusFallback?: () => void;
}) {
  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent
        data-chat-artifact=""
        className="inset-0 top-0 left-0 flex h-dvh max-h-none w-full max-w-none translate-x-0 translate-y-0 flex-col rounded-none border-0 p-0"
        onEscapeKeyDown={(event) => {
          // Closed here, and marked handled so the chat's Escape does not also stop the answer.
          event.preventDefault();
          onClose();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          restoreFocus(opener, onRestoreFocusFallback);
        }}
      >
        <header className="flex shrink-0 items-center gap-2 border-b border-base-content/10 px-2 py-2">
          <button type="button" onClick={onClose} className="btn btn-ghost btn-sm">
            <ArrowLeft data-icon="inline-start" aria-hidden="true" />
            Back to chat
          </button>
          <div className="min-w-0 flex-1">
            <DialogTitle>{TITLE}</DialogTitle>
            <DialogDescription className="text-xs text-base-content/60">
              {DESCRIPTION}
            </DialogDescription>
          </div>
        </header>
        <div className="flex min-h-0 flex-1 flex-col pt-2">
          <ArtifactBody artifact={artifact} />
        </div>
      </DialogContent>
    </Dialog>
  );
}

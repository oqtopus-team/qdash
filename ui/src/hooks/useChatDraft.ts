import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  NEW_CHAT_DRAFT_KEY,
  mergeReturnedDraft,
  readChatDraft,
  subscribeReturnedDrafts,
  takeReturnedDraft,
  writeChatDraft,
} from "@/lib/chatDrafts";

interface ChatDraft {
  /** The text in the composer. */
  text: string;
  /** Set the text; "" (as after a successful send) forgets the draft. */
  setText: (text: string) => void;
  /** Whether the text is kept across a reload; false when it is too long to store. */
  stored: boolean;
  /**
   * Set the draft of another chat, such as one just started that this composer is switching
   * to. `setText` would write it under the chat shown now, which the switch then replaces.
   */
  setTextOf: (chatId: string, text: string) => void;
}

interface KeyedDraft {
  key: string;
  text: string;
  stored: boolean;
}

/**
 * The composer text of one chat, remembered across chat switches and reloads.
 *
 * `chatId` is the chat's id, or null for a new chat that has none yet; `scope` keeps
 * the drafts of different users on one browser apart. A message the server refuses after
 * it was sent comes back here, ahead of anything typed since.
 */
export function useChatDraft(chatId: string | null | undefined, scope = ""): ChatDraft {
  const key = `${scope}:${chatId ?? NEW_CHAT_DRAFT_KEY}`;
  const [draft, setDraft] = useState<KeyedDraft>(() => ({
    key,
    text: readChatDraft(key),
    stored: true,
  }));
  // A draft set for another chat, held apart from the shown one until that chat is shown,
  // so it survives storage refusing it and any render of the current chat before the switch.
  const [pending, setPending] = useState<KeyedDraft | null>(null);

  // Another chat's draft is never shown: on a switch, load the new chat's draft in this render.
  let current = draft;
  if (draft.key !== key) {
    current = pending?.key === key ? pending : { key, text: readChatDraft(key), stored: true };
    setDraft(current);
    if (pending?.key === key) setPending(null);
  }

  const setText = useCallback(
    (text: string) => {
      const stored = writeChatDraft(key, text);
      setDraft({ key, text, stored });
    },
    [key],
  );

  const setTextOf = useCallback(
    (otherChatId: string, text: string) => {
      const otherKey = `${scope}:${otherChatId}`;
      if (otherKey === key) {
        setText(text);
        return;
      }
      const stored = writeChatDraft(otherKey, text);
      setPending({ key: otherKey, text, stored });
    },
    [key, scope, setText],
  );

  const latestText = useRef(current.text);
  useLayoutEffect(() => {
    latestText.current = current.text;
  });

  useEffect(() => {
    if (!chatId) return;
    const takeBack = () => {
      const returned = takeReturnedDraft(chatId);
      if (returned !== undefined) setText(mergeReturnedDraft(latestText.current, returned));
    };
    takeBack();
    return subscribeReturnedDrafts(takeBack);
  }, [chatId, setText]);

  return { text: current.text, setText, stored: current.stored, setTextOf };
}

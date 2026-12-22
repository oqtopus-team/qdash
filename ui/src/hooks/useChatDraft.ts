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
  const [draft, setDraft] = useState(() => ({ key, text: readChatDraft(key), stored: true }));

  // Another chat's draft is never shown: on a switch, load the new chat's draft in this render.
  let current = draft;
  if (draft.key !== key) {
    current = { key, text: readChatDraft(key), stored: true };
    setDraft(current);
  }

  const setText = useCallback(
    (text: string) => {
      const stored = writeChatDraft(key, text);
      setDraft({ key, text, stored });
    },
    [key],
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

  return { text: current.text, setText, stored: current.stored };
}

/**
 * Unsent composer text, kept in localStorage per chat so switching chats or reloading
 * the page gives each one back its own draft. Storage is a convenience: when it is full,
 * disabled, or holds something unreadable, drafts simply are not remembered.
 */

const STORAGE_KEY = "qdash.chat.drafts.v1";
/** The most drafts kept; the least recently edited go first. */
export const MAX_CHAT_DRAFTS = 20;
/**
 * The longest draft kept. Chat messages have no length limit of their own short of the
 * runtime's request size, so this only bounds what one draft may take of the storage quota.
 */
export const MAX_CHAT_DRAFT_CHARS = 100_000;

/** The key of a chat that has no id yet, before its first message is sent. */
export const NEW_CHAT_DRAFT_KEY = "new";

interface StoredDraft {
  text: string;
  /** When the draft was last edited, in milliseconds since the epoch. */
  at: number;
}

type DraftStore = Record<string, StoredDraft>;

function isStoredDraft(value: unknown): value is StoredDraft {
  if (typeof value !== "object" || value === null) return false;
  const draft = value as Partial<StoredDraft>;
  return typeof draft.text === "string" && typeof draft.at === "number";
}

function readStore(): DraftStore {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return {};
    const store: DraftStore = {};
    for (const [key, draft] of Object.entries(parsed)) {
      if (isStoredDraft(draft)) store[key] = draft;
    }
    return store;
  } catch {
    return {};
  }
}

/** The newest drafts, at most `limit` of them. */
function newest(store: DraftStore, limit: number): DraftStore {
  const entries = Object.entries(store).sort(([, a], [, b]) => b.at - a.at);
  return Object.fromEntries(entries.slice(0, limit));
}

/** Store the drafts, giving up the oldest ones while the quota is full; false if none fit. */
function writeStore(store: DraftStore): boolean {
  let kept = newest(store, MAX_CHAT_DRAFTS);
  for (;;) {
    try {
      if (Object.keys(kept).length === 0) localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, JSON.stringify(kept));
      return true;
    } catch {
      const count = Object.keys(kept).length;
      if (count <= 1) return false;
      kept = newest(kept, count - 1);
    }
  }
}

/** The draft of one chat, or "" when it has none. */
export function readChatDraft(key: string): string {
  return readStore()[key]?.text ?? "";
}

/**
 * Remember a chat's draft; blank text forgets it. Returns whether the draft is kept in
 * full. A draft is never stored cut short: one too long or too big for the quota is not
 * stored at all, and an older copy of it is dropped so a reload does not bring that back.
 */
export function writeChatDraft(key: string, text: string, now: number = Date.now()): boolean {
  const store = readStore();
  if (!text.trim()) {
    if (key in store) {
      delete store[key];
      writeStore(store);
    }
    return true;
  }
  if (text.length <= MAX_CHAT_DRAFT_CHARS) {
    // The draft just edited is the newest, so pruning gives it up last.
    if (writeStore({ ...store, [key]: { text, at: now } })) return true;
  }
  if (key in store) {
    delete store[key];
    // Smaller than what was stored before, so it fits.
    writeStore(store);
  }
  return false;
}

/**
 * Messages the server refused after the composer was cleared, by chat id, until that
 * chat's composer takes them back. Kept in memory: a refusal is reported to this tab.
 */
const returnedDrafts = new Map<string, string>();
const returnListeners = new Set<() => void>();

/** Give a refused message back to its chat's composer. */
export function returnChatDraft(chatId: string, text: string): void {
  if (!text.trim()) return;
  const waiting = returnedDrafts.get(chatId);
  returnedDrafts.set(chatId, waiting ? mergeReturnedDraft(waiting, text) : text);
  returnListeners.forEach((listener) => listener());
}

/** The message returned to a chat, removed from the waiting ones; undefined if none. */
export function takeReturnedDraft(chatId: string): string | undefined {
  const text = returnedDrafts.get(chatId);
  returnedDrafts.delete(chatId);
  return text;
}

export function subscribeReturnedDrafts(listener: () => void): () => void {
  returnListeners.add(listener);
  return () => returnListeners.delete(listener);
}

/**
 * A returned message with what the user typed since: the returned text comes first, as it
 * was written first, and nothing typed since is replaced.
 */
export function mergeReturnedDraft(current: string, returned: string): string {
  if (!current.trim() || current.trim() === returned.trim()) return returned;
  if (current.includes(returned)) return current;
  return `${returned}\n\n${current}`;
}

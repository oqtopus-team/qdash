// @vitest-environment happy-dom
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import {
  MAX_CHAT_DRAFT_CHARS,
  MAX_CHAT_DRAFTS,
  mergeReturnedDraft,
  readChatDraft,
  writeChatDraft,
} from "../chatDrafts";

const STORAGE_KEY = "qdash.chat.drafts.v1";

beforeEach(() => localStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("chat drafts", () => {
  it("keeps one draft per chat and forgets a blank one", () => {
    writeChatDraft("u:a", "first");
    writeChatDraft("u:b", "second");
    expect(readChatDraft("u:a")).toBe("first");
    expect(readChatDraft("u:b")).toBe("second");
    expect(readChatDraft("u:c")).toBe("");

    writeChatDraft("u:a", "  \n");
    expect(readChatDraft("u:a")).toBe("");
    expect(readChatDraft("u:b")).toBe("second");
    writeChatDraft("u:b", "");
    expect(localStorage.getItem(STORAGE_KEY)).toBeNull();
  });

  it("keeps the most recently edited drafts up to the cap", () => {
    for (let i = 0; i <= MAX_CHAT_DRAFTS; i++) writeChatDraft(`u:${i}`, `draft ${i}`, 1000 + i);
    expect(readChatDraft("u:0")).toBe("");
    expect(readChatDraft("u:1")).toBe("draft 1");
    expect(readChatDraft(`u:${MAX_CHAT_DRAFTS}`)).toBe(`draft ${MAX_CHAT_DRAFTS}`);
  });

  it("never stores a draft cut short", () => {
    expect(writeChatDraft("u:a", "earlier copy")).toBe(true);
    expect(writeChatDraft("u:a", "x".repeat(MAX_CHAT_DRAFT_CHARS + 1))).toBe(false);
    // Neither a shortened copy nor the earlier one comes back.
    expect(readChatDraft("u:a")).toBe("");
    expect(writeChatDraft("u:a", "x".repeat(MAX_CHAT_DRAFT_CHARS))).toBe(true);
    expect(readChatDraft("u:a")).toHaveLength(MAX_CHAT_DRAFT_CHARS);
  });

  it("reads unreadable storage as no drafts", () => {
    localStorage.setItem(STORAGE_KEY, "{not json");
    expect(readChatDraft("u:a")).toBe("");
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ "u:a": { text: 3 }, "u:b": "x" }));
    expect(readChatDraft("u:a")).toBe("");
    writeChatDraft("u:c", "kept");
    expect(JSON.parse(localStorage.getItem(STORAGE_KEY)!)).toEqual({
      "u:c": { text: "kept", at: expect.any(Number) },
    });
  });

  it("reports a draft the quota cannot hold and drops its older copy", () => {
    writeChatDraft("u:new", "older copy", 1);
    writeChatDraft("u:other", "other", 2);
    const write = Storage.prototype.setItem;
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (
      this: Storage,
      key: string,
      value: string,
    ) {
      if (value.includes("too big")) throw new DOMException("full", "QuotaExceededError");
      write.call(this, key, value);
    });
    expect(writeChatDraft("u:new", "too big", 3)).toBe(false);
    expect(readChatDraft("u:new")).toBe("");
    expect(readChatDraft("u:other")).toBe("other");
  });

  it("prunes the oldest drafts until a write fits", () => {
    writeChatDraft("u:old", "old", 1);
    writeChatDraft("u:mid", "mid", 2);
    const write = Storage.prototype.setItem;
    vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (
      this: Storage,
      key: string,
      value: string,
    ) {
      if (Object.keys(JSON.parse(value)).length > 2) {
        throw new DOMException("full", "QuotaExceededError");
      }
      write.call(this, key, value);
    });
    writeChatDraft("u:new", "new", 3);
    expect(readChatDraft("u:new")).toBe("new");
    expect(readChatDraft("u:mid")).toBe("mid");
    expect(readChatDraft("u:old")).toBe("");
  });

  it("survives storage that cannot be read", () => {
    vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    expect(readChatDraft("u:a")).toBe("");
    expect(() => writeChatDraft("u:a", "text")).not.toThrow();
  });

  it("merges a returned message without replacing newer text", () => {
    expect(mergeReturnedDraft("", "refused")).toBe("refused");
    expect(mergeReturnedDraft(" refused ", "refused")).toBe("refused");
    expect(mergeReturnedDraft("newer", "refused")).toBe("refused\n\nnewer");
    expect(mergeReturnedDraft("refused\n\nnewer", "refused")).toBe("refused\n\nnewer");
  });
});

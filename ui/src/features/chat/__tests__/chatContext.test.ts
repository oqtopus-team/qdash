import { describe, expect, it } from "vite-plus/test";
import {
  compactCommand,
  contextLevel,
  formatShare,
  formatTokens,
} from "@/features/chat/useChatContext";
import { compactionIndex } from "@/features/chat/ChatCompactionBoundary";
import type { ChatMessage } from "@/types/agentChat";

describe("chat context helpers", () => {
  it("reads /compact with an optional focus and nothing else", () => {
    expect(compactCommand("/compact")).toBe("");
    expect(compactCommand("  /compact   keep chip IDs  ")).toBe("keep chip IDs");
    expect(compactCommand("/compact\nkeep\nlines")).toBe("keep\nlines");
    expect(compactCommand("/compacting")).toBeNull();
    expect(compactCommand("please /compact")).toBeNull();
    expect(compactCommand("/skill:compact")).toBeNull();
  });

  it("colors the context by how full it is", () => {
    expect(contextLevel(null)).toBe("normal");
    expect(contextLevel(0.74)).toBe("normal");
    expect(contextLevel(0.75)).toBe("warning");
    expect(contextLevel(0.9)).toBe("error");
  });

  it("formats token counts and shares compactly", () => {
    expect(formatTokens(950)).toBe("950");
    expect(formatTokens(1_500)).toBe("1.5k");
    expect(formatTokens(84_321)).toBe("84k");
    expect(formatTokens(200_000)).toBe("200k");
    expect(formatTokens(1_000_000)).toBe("1M");
    expect(formatShare(0.4213, 84_000)).toBe("42%");
    expect(formatShare(0.001, 120)).toBe("<1%");
    expect(formatShare(0, 0)).toBe("0%");
  });

  it("places a compaction before the first entry it keeps", () => {
    const messages: ChatMessage[] = [
      { role: "user", content: "Q1" },
      { role: "assistant", content: "A1", entryId: "5" },
      { role: "user", content: "Q2" },
      { role: "assistant", content: "A2", entryId: "12" },
      { role: "user", content: "Q3" },
      { role: "assistant", content: "A3", entryId: "30" },
    ];
    // A cut at a question (11): Q2 and A2 are kept, so the boundary follows A1, though the
    // summary (31) is newer than every kept answer.
    expect(compactionIndex(messages, { entry_id: "31", first_kept_entry_id: "11" })).toBe(1);
    // A cut at an answer (A2, 12): Q2 was summarized, so the boundary sits between Q2 and A2.
    expect(compactionIndex(messages, { entry_id: "31", first_kept_entry_id: "12" })).toBe(2);
    expect(compactionIndex(messages, { entry_id: "31", first_kept_entry_id: "30" })).toBe(4);
    // A cut at or before the first message keeps everything below the boundary.
    expect(compactionIndex(messages, { entry_id: "31", first_kept_entry_id: "3" })).toBe(-1);
    const answerFirst: ChatMessage[] = [{ role: "assistant", content: "A0", entryId: "2" }];
    expect(compactionIndex(answerFirst, { entry_id: "9", first_kept_entry_id: "2" })).toBe(-1);
    // Without the first kept entry, the summary's own entry is the best guess.
    expect(compactionIndex(messages, { entry_id: "20", first_kept_entry_id: null })).toBe(3);
    expect(compactionIndex(messages, { entry_id: "20" })).toBe(3);
    // The fallback is the summary itself, never kept: an answer at its ID stays above.
    expect(compactionIndex(messages, { entry_id: "12" })).toBe(1);
    expect(compactionIndex([{ role: "user", content: "Q" }], { entry_id: "9" })).toBe(-1);
  });
});

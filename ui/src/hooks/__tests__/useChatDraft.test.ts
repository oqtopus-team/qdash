// @vitest-environment happy-dom
import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vite-plus/test";
import { MAX_CHAT_DRAFT_CHARS, readChatDraft, returnChatDraft } from "@/lib/chatDrafts";
import { useChatDraft } from "../useChatDraft";

beforeEach(() => localStorage.clear());
afterEach(cleanup);

const render = (chatId: string | null, scope = "alice") =>
  renderHook(({ id, user }) => useChatDraft(id, user), {
    initialProps: { id: chatId, user: scope },
  });

describe("useChatDraft", () => {
  it("gives each chat back its own draft when switching", () => {
    const { result, rerender } = render("a");
    act(() => result.current.setText("draft for a"));

    rerender({ id: "b", user: "alice" });
    expect(result.current.text).toBe("");
    act(() => result.current.setText("draft for b"));

    rerender({ id: "a", user: "alice" });
    expect(result.current.text).toBe("draft for a");
    rerender({ id: "b", user: "alice" });
    expect(result.current.text).toBe("draft for b");
  });

  it("restores the draft after a reload", () => {
    const first = render("a");
    act(() => first.result.current.setText("unsent"));
    first.unmount();
    expect(render("a").result.current.text).toBe("unsent");
  });

  it("keeps a new chat's draft apart from saved chats and other users", () => {
    const { result, rerender } = render(null);
    act(() => result.current.setText("new chat text"));
    rerender({ id: "a", user: "alice" });
    expect(result.current.text).toBe("");
    rerender({ id: null, user: "bob" });
    expect(result.current.text).toBe("");
    rerender({ id: null, user: "alice" });
    expect(result.current.text).toBe("new chat text");
  });

  it("forgets the draft when the text is cleared, as after a send", () => {
    const { result } = render("a");
    act(() => result.current.setText("sending"));
    const clear = result.current.setText;
    act(() => clear(""));
    expect(result.current.text).toBe("");
    expect(readChatDraft("alice:a")).toBe("");
  });

  it("clears the chat it was set for, even after a switch", () => {
    const { result, rerender } = render(null);
    act(() => result.current.setText("first message"));
    const clearNewChat = result.current.setText;
    // The first send gives the chat its id before the cleared text lands.
    rerender({ id: "created", user: "alice" });
    act(() => clearNewChat(""));
    rerender({ id: null, user: "alice" });
    expect(result.current.text).toBe("");
  });

  it("says when a draft is too long to keep, and keeps the text on screen", () => {
    const { result } = render("a");
    act(() => result.current.setText("short"));
    expect(result.current.stored).toBe(true);
    const long = "x".repeat(MAX_CHAT_DRAFT_CHARS + 1);
    act(() => result.current.setText(long));
    expect(result.current.text).toBe(long);
    expect(result.current.stored).toBe(false);
    // No stale or shortened copy comes back after a reload.
    expect(readChatDraft("alice:a")).toBe("");
  });

  it("takes back a refused message ahead of what was typed since", () => {
    const { result } = render("a");
    act(() => returnChatDraft("a", "refused question"));
    expect(result.current.text).toBe("refused question");
    expect(readChatDraft("alice:a")).toBe("refused question");

    act(() => result.current.setText("newer text"));
    act(() => returnChatDraft("a", "second refusal"));
    expect(result.current.text).toBe("second refusal\n\nnewer text");
    // Another chat's refusal waits for that chat.
    act(() => returnChatDraft("b", "for b"));
    expect(result.current.text).toBe("second refusal\n\nnewer text");
  });

  it("gives a refused message to its chat once that chat is shown", () => {
    const { result, rerender } = render("a");
    act(() => returnChatDraft("b", "for b"));
    rerender({ id: "b", user: "alice" });
    expect(result.current.text).toBe("for b");
    rerender({ id: "a", user: "alice" });
    rerender({ id: "b", user: "alice" });
    expect(result.current.text).toBe("for b");
  });
});

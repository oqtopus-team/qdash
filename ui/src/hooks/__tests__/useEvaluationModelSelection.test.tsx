import { QueryClient, QueryClientProvider, focusManager } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useChatModelSelection } from "../useChatModelSelection";
import { useEvaluationModelSelection } from "../useEvaluationModelSelection";

const customInstance = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/custom-instance", () => ({ customInstance }));

const ISING = { provider: "openai-compatible-evaluation", name: "ising" };
const GEMINI = { provider: "google", name: "gemini-4-neon", reasoning_effort: "medium" };
const SOL = { provider: "openai", name: "gpt-6-sol" };

function serveModels(...evaluationModels: object[]) {
  customInstance.mockResolvedValue({
    data: { enabled: true, chat_models: [SOL], evaluation_models: evaluationModels },
  });
}

function wrapper() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={client}>{children}</QueryClientProvider>
  );
}

/** Settings and an evaluation dialog mounted side by side, next to a chat. */
function useSurfaces() {
  return {
    settings: useEvaluationModelSelection(),
    dialog: useEvaluationModelSelection(),
    chat: useChatModelSelection(),
  };
}

beforeEach(() => {
  localStorage.clear();
  customInstance.mockReset();
});

afterEach(() => {
  focusManager.setFocused(undefined);
});

describe("useEvaluationModelSelection", () => {
  it("defaults to the first available model and shares a choice apart from the chat model", async () => {
    serveModels(ISING, GEMINI);
    const { result } = renderHook(useSurfaces, { wrapper: wrapper() });
    expect(result.current.dialog.status).toBe("loading");
    await waitFor(() => expect(result.current.dialog.status).toBe("ready"));
    expect(result.current.dialog.selected).toMatchObject({
      key: "default",
      label: "ising",
      resolvedModel: ISING,
    });

    act(() => result.current.settings.select("model:google:gemini-4-neon"));
    expect(result.current.dialog.selected.resolvedModel).toEqual(GEMINI);
    expect(localStorage.getItem("qdash_evaluation_model_key")).toBe("model:google:gemini-4-neon");
    expect(localStorage.getItem("qdash_chat_model_key")).toBeNull();
    expect(result.current.chat.selected.resolvedModel).toEqual(SOL);
  });

  it("falls back to the default when a remembered model loses its key", async () => {
    localStorage.setItem("qdash_evaluation_model_key", "model:google:gemini-4-neon");
    serveModels(ISING, GEMINI);
    const { result } = renderHook(useSurfaces, { wrapper: wrapper() });
    await waitFor(() => expect(result.current.dialog.selected.label).toBe("gemini-4-neon"));

    // GEMINI_API_KEY was removed; the user comes back to the tab.
    serveModels(ISING);
    act(() => {
      focusManager.setFocused(false);
      focusManager.setFocused(true);
    });

    await waitFor(() => expect(result.current.dialog.options).toHaveLength(1));
    expect(result.current.dialog.selected).toMatchObject({ key: "default", resolvedModel: ISING });
    expect(result.current.settings.unavailableModel).toBe("google:gemini-4-neon");
  });

  it("keeps a remembered model that became the default without a warning", async () => {
    localStorage.setItem("qdash_evaluation_model_key", "model:google:gemini-4-neon");
    serveModels(GEMINI);
    const { result } = renderHook(useSurfaces, { wrapper: wrapper() });
    await waitFor(() => expect(result.current.dialog.status).toBe("ready"));
    expect(result.current.dialog.selected).toMatchObject({
      isConfiguredDefault: true,
      resolvedModel: GEMINI,
    });
    expect(result.current.dialog.unavailableModel).toBeNull();
  });

  it("offers no model when none has its API key set", async () => {
    serveModels();
    const { result } = renderHook(useSurfaces, { wrapper: wrapper() });
    await waitFor(() => expect(result.current.dialog.status).toBe("none"));
    expect(result.current.dialog.selected).toMatchObject({
      label: "No evaluation model available",
      resolvedModel: null,
    });
    // The chat models are listed on their own.
    expect(result.current.chat.status).toBe("ready");
  });

  it("falls back to the configured default when the list fails to load", async () => {
    customInstance.mockRejectedValue(new Error("down"));
    const { result } = renderHook(useSurfaces, { wrapper: wrapper() });
    await waitFor(() => expect(result.current.dialog.status).toBe("error"));
    expect(result.current.dialog.selected).toMatchObject({ label: "Configured default" });
  });
});

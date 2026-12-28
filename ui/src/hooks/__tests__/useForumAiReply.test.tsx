import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { resetFeatures, setFeatureUnavailable } from "@/test/runtimeCapabilities";

import { useForumAiReply } from "../useForumAiReply";

vi.mock(
  "@/contexts/RuntimeCapabilitiesContext",
  async () => (await import("@/test/runtimeCapabilities")).runtimeCapabilitiesMocks,
);

afterEach(() => {
  cleanup();
  resetFeatures();
  vi.unstubAllGlobals();
});

describe("useForumAiReply", () => {
  it("says why no reply comes instead of asking a server without the Agent Runtime", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    setFeatureUnavailable("agent_runtime", "Docker Compose only.");
    const onComplete = vi.fn();
    const { result } = renderHook(() => useForumAiReply());

    await act(() => result.current.triggerAiReply("post-1", "@qdash why?", onComplete));

    expect(result.current.error).toBe("@qdash cannot reply: Docker Compose only.");
    expect(result.current.isGenerating).toBe(false);
    expect(fetchMock).not.toHaveBeenCalled();
    expect(onComplete).not.toHaveBeenCalled();
  });
});

import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vite-plus/test";

import { useNoteSave } from "@/hooks/useNoteSave";

describe("useNoteSave", () => {
  it("turns a rejected save into a message that the next save clears", async () => {
    const { result } = renderHook(() => useNoteSave());

    await act(() => result.current.run(() => Promise.reject(new Error("offline"))));
    expect(result.current.error).toBe("offline");

    await act(() => result.current.run(async () => {}));
    expect(result.current.error).toBeNull();
  });
});

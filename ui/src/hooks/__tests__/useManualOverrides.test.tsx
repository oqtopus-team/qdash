import { renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vite-plus/test";

import { useManualOverrides } from "../useManualOverrides";

const getManualEdits = vi.fn();
vi.mock("@/client/calibration/calibration", () => ({
  useGetManualEdits: (...args: unknown[]) => getManualEdits(...args),
}));

describe("useManualOverrides", () => {
  beforeEach(() => {
    getManualEdits.mockReset();
    getManualEdits.mockReturnValue({
      data: { data: { edits: [{ parameter_name: "t1", value: 42, edited_at: null }] } },
    });
  });

  it("reads only the edits recorded on the chip, since qubit ids repeat across chips", () => {
    const { result } = renderHook(() => useManualOverrides("64Qv3", "Q00"));

    expect(getManualEdits).toHaveBeenCalledWith("Q00", { chip_id: "64Qv3" }, expect.anything());
    expect(result.current).toEqual({ t1: { currentValue: 42, editedAt: undefined } });
  });

  it("reads every chip when no chip is known", () => {
    renderHook(() => useManualOverrides("", "Q00"));

    expect(getManualEdits).toHaveBeenCalledWith("Q00", undefined, expect.anything());
  });
});

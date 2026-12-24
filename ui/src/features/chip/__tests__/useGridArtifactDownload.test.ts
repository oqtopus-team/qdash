// @vitest-environment happy-dom
import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import type { Task } from "@/schemas";

import { useGridArtifactDownload } from "../useGridArtifactDownload";

const { downloadFiguresAsZip, saveBlob } = vi.hoisted(() => ({
  downloadFiguresAsZip: vi.fn(),
  saveBlob: vi.fn(),
}));

vi.mock("@/client/task-result/task-result", () => ({ downloadFiguresAsZip }));
vi.mock("@/lib/utils/download", () => ({ saveBlob }));
vi.mock("@/components/ui/Toast", () => ({ useToast: () => ({ error: vi.fn() }) }));

const tasksById: Record<string, Task> = {
  "0": {
    name: "CheckRabi",
    figure_path: ["/fig/a.png"],
    json_figure_path: [],
    raw_data_path: ["/raw/CheckRabi_0_raw_0.nc", "/raw/CheckRabi_0_raw_1.h5"],
  },
  "1": {
    name: "CheckRabi",
    figure_path: [],
    json_figure_path: [],
    raw_data_path: ["/raw/CheckRabi_1_raw_0.json", "/raw/CheckRabi_1_raw_1.NPZ"],
  },
};

afterEach(() => {
  downloadFiguresAsZip.mockReset();
  saveBlob.mockReset();
});

describe("useGridArtifactDownload", () => {
  it("counts and downloads raw data in every format, not only NetCDF", async () => {
    downloadFiguresAsZip.mockResolvedValueOnce({ data: new Blob(["zip"]) });
    const { result } = renderHook(() =>
      useGridArtifactDownload({
        tasksById,
        downloadableIds: ["0", "1"],
        zipFilename: "rabi.zip",
      }),
    );

    act(() => result.current.start());
    expect(result.current.counts).toEqual({ figureImages: 1, jsonFigures: 0, rawData: 4 });

    await act(() => result.current.download());

    expect(downloadFiguresAsZip).toHaveBeenCalledWith(
      {
        paths: [
          "/raw/CheckRabi_0_raw_0.nc",
          "/raw/CheckRabi_0_raw_1.h5",
          "/raw/CheckRabi_1_raw_0.json",
          "/raw/CheckRabi_1_raw_1.NPZ",
        ],
        filename: "rabi.zip",
      },
      { responseType: "blob" },
    );
    expect(saveBlob).toHaveBeenCalledWith(expect.any(Blob), "rabi.zip");
  });
});

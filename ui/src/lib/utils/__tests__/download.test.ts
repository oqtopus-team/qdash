import { describe, expect, it } from "vite-plus/test";

import { downloadFilename } from "@/lib/utils/download";

describe("downloadFilename", () => {
  it.each([
    ['attachment; filename="chip-1.qdash.zip"', "chip-1.qdash.zip"],
    ["attachment; filename=chip-1.qdash.zip", "chip-1.qdash.zip"],
    [`attachment; filename="a.zip"; filename*=UTF-8''chip%201.zip`, "chip 1.zip"],
    [`attachment; filename="a.zip"; filename*=UTF-8''%E0%A4%A`, "a.zip"],
    ["attachment", "fallback.zip"],
    [undefined, "fallback.zip"],
  ])("reads %s as %s", (header, expected) => {
    expect(downloadFilename(header, "fallback.zip")).toBe(expected);
  });
});

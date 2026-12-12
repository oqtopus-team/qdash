import { describe, expect, it } from "vite-plus/test";

import {
  chipHasQubit,
  parseQubitQuery,
  qubitHref,
  resolveActiveChip,
} from "@/components/layout/command-palette/qubitJump";

describe("parseQubitQuery", () => {
  it.each([
    ["q0", "0"],
    ["Q05", "5"],
    ["qubit 12", "12"],
    ["Qubit12", "12"],
    ["q 7", "7"],
    ["05", "5"],
    ["12", "12"],
    ["  Q3  ", "3"],
    ["00", "0"],
  ])("reads %s as qubit %s", (search, qubitId) => {
    expect(parseQubitQuery(search)).toBe(qubitId);
  });

  it.each(["", "q", "qubit", "Overview", "q1a", "12345", "coupling 1-2", "qq1", "-1"])(
    "does not read %s as a qubit",
    (search) => {
      expect(parseQubitQuery(search)).toBeNull();
    },
  );
});

describe("resolveActiveChip", () => {
  const chips = [
    { chip_id: "old", installed_at: "2024-01-01T00:00:00Z" },
    { chip_id: "retired", installed_at: "2026-06-01T00:00:00Z", activity_status: "inactive" },
    { chip_id: "latest", installed_at: "2025-01-01T00:00:00Z" },
  ] as const;

  it("uses the chip of a chip route", () => {
    expect(resolveActiveChip(chips, "/chip/old/qubit/3", "latest")?.chip_id).toBe("old");
    expect(resolveActiveChip(chips, "/execution/old/exec-1", null)?.chip_id).toBe("old");
  });

  it("tries the chip URL parameter when the project lacks the route's chip", () => {
    expect(resolveActiveChip(chips, "/chip/gone/qubit/0", "old")?.chip_id).toBe("old");
    expect(resolveActiveChip(chips, "/chip/gone/qubit/0", "gone-too")?.chip_id).toBe("latest");
  });

  it("uses the chip URL parameter", () => {
    expect(resolveActiveChip(chips, "/metrics", "old")?.chip_id).toBe("old");
  });

  it("falls back to the newest active chip", () => {
    expect(resolveActiveChip(chips, "/overview", null)?.chip_id).toBe("latest");
    // A chip the project does not have is not used.
    expect(resolveActiveChip(chips, "/metrics", "other-project")?.chip_id).toBe("latest");
  });

  it("returns null without chips", () => {
    expect(resolveActiveChip([], "/chip/old/qubit/1", "old")).toBeNull();
  });
});

describe("chipHasQubit", () => {
  it("bounds the qubit by the chip's qubit count, then its size", () => {
    expect(chipHasQubit({ chip_id: "c", qubit_count: 16 }, "15")).toBe(true);
    expect(chipHasQubit({ chip_id: "c", qubit_count: 16 }, "16")).toBe(false);
    expect(chipHasQubit({ chip_id: "c", size: 64 }, "63")).toBe(true);
    expect(chipHasQubit({ chip_id: "c", size: 64 }, "64")).toBe(false);
  });

  it("accepts no qubit when the chip reports zero qubits", () => {
    expect(chipHasQubit({ chip_id: "c", size: 64, qubit_count: 0 }, "0")).toBe(false);
    expect(chipHasQubit({ chip_id: "c", size: 64, qubit_count: 0 }, "999")).toBe(false);
  });

  it("accepts any qubit when the chip does not report a count", () => {
    expect(chipHasQubit({ chip_id: "c" }, "999")).toBe(true);
  });
});

it("encodes the chip and qubit into the qubit page link", () => {
  expect(qubitHref("chip/a b", "5")).toBe("/chip/chip%2Fa%20b/qubit/5");
});

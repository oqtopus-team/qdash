import { describe, it, expect } from "vite-plus/test";

import {
  dateTimeLocalToDate,
  dateToDateInput,
  dateToDateKey,
  dateToDateTimeLocal,
  formatDateTime,
  formatElapsedTime,
  formatRelativeFutureTime,
  formatRelativeTime,
  getTimezoneOffsetString,
  toIsoSeconds,
  toDateTimeLocal,
} from "../datetime";

describe("getTimezoneOffsetString", () => {
  it("returns +09:00 for Asia/Tokyo", () => {
    expect(getTimezoneOffsetString("Asia/Tokyo")).toBe("+09:00");
  });

  it("returns +00:00 for UTC", () => {
    expect(getTimezoneOffsetString("UTC")).toBe("+00:00");
  });

  it("returns a valid offset for America/New_York", () => {
    const offset = getTimezoneOffsetString("America/New_York");
    expect(offset).toMatch(/^-0[45]:00$/);
  });
});

describe("toIsoSeconds", () => {
  it("appends seconds and timezone offset to 16-char datetime", () => {
    const result = toIsoSeconds("2024-06-15T12:00", "Asia/Tokyo");
    expect(result).toBe("2024-06-15T12:00:00+09:00");
  });

  it("returns input unchanged when length is not 16", () => {
    const input = "2024-06-15T12:00:00+09:00";
    expect(toIsoSeconds(input, "Asia/Tokyo")).toBe(input);
  });
});

describe("toDateTimeLocal", () => {
  it("converts UTC ISO input to configured timezone datetime-local", () => {
    expect(toDateTimeLocal("2024-06-15T03:00:00+00:00", "Asia/Tokyo")).toBe("2024-06-15T12:00");
  });

  it("treats timezone-less datetime input as UTC", () => {
    expect(toDateTimeLocal("2024-06-15T03:00:00", "Asia/Tokyo")).toBe("2024-06-15T12:00");
  });

  it("appends T00:00 when input has no T", () => {
    expect(toDateTimeLocal("2024-06-15", "Asia/Tokyo")).toBe("2024-06-15T00:00");
  });
});

describe("formatDateTime", () => {
  it("treats timezone-less datetime input as UTC", () => {
    expect(formatDateTime("2024-06-15T03:00:00", "yyyy-MM-dd HH:mm", "Asia/Tokyo")).toBe(
      "2024-06-15 12:00",
    );
  });
});

describe("formatRelativeTime", () => {
  it("does not apply the display timezone offset to relative differences", () => {
    const now = new Date("2024-06-15T03:05:00Z").getTime();
    const originalNow = Date.now;
    Date.now = () => now;

    try {
      expect(formatRelativeTime("2024-06-15T03:00:00", "Asia/Tokyo")).toBe("5m ago");
    } finally {
      Date.now = originalNow;
    }
  });
});

describe("formatRelativeFutureTime", () => {
  it("formats future times relative to now", () => {
    const now = new Date("2024-06-15T03:00:00Z").getTime();
    const originalNow = Date.now;
    Date.now = () => now;

    try {
      expect(formatRelativeFutureTime("2024-06-15T03:30:00Z")).toBe("in 30m");
      expect(formatRelativeFutureTime("2024-06-15T06:00:00Z")).toBe("in 3h");
      expect(formatRelativeFutureTime("2024-06-17T03:00:00Z")).toBe("in 2d");
      expect(formatRelativeFutureTime("2024-06-15T02:00:00Z")).toBe("now");
      expect(formatRelativeFutureTime(null)).toBe("");
    } finally {
      Date.now = originalNow;
    }
  });
});

describe("dateToDateInput", () => {
  it("formats a Date in the configured timezone", () => {
    expect(dateToDateInput(new Date("2024-06-14T15:00:00.000Z"), "Asia/Tokyo")).toBe("2024-06-15");
  });
});

describe("dateToDateKey", () => {
  it("formats a Date as the task-result API date key in the configured timezone", () => {
    expect(dateToDateKey(new Date("2024-06-14T15:00:00.000Z"), "Asia/Tokyo")).toBe("20240615");
  });
});

describe("dateToDateTimeLocal", () => {
  it("formats a Date in the configured timezone for datetime-local inputs", () => {
    expect(dateToDateTimeLocal(new Date("2024-06-15T03:30:00.000Z"), "Asia/Tokyo")).toBe(
      "2024-06-15T12:30",
    );
  });
});

describe("dateTimeLocalToDate", () => {
  it("parses a valid datetime-local value in the given timezone", () => {
    const result = dateTimeLocalToDate("2024-06-15T12:30", "Asia/Tokyo");
    expect(result?.toISOString()).toBe("2024-06-15T03:30:00.000Z");
  });

  it("returns null for a malformed value", () => {
    expect(dateTimeLocalToDate("2024-06-15", "Asia/Tokyo")).toBeNull();
    expect(dateTimeLocalToDate("2024-06-15T12:30:00", "Asia/Tokyo")).toBeNull();
    expect(dateTimeLocalToDate("not-a-date", "Asia/Tokyo")).toBeNull();
    expect(dateTimeLocalToDate("", "Asia/Tokyo")).toBeNull();
  });

  it("returns null for a calendar date that does not exist", () => {
    expect(dateTimeLocalToDate("2026-02-30T00:00", "Asia/Tokyo")).toBeNull();
  });

  it("returns null for an out-of-range hour", () => {
    expect(dateTimeLocalToDate("2026-02-20T24:00", "Asia/Tokyo")).toBeNull();
  });

  it("computes real elapsed time across a DST transition in America/New_York", () => {
    const start = dateTimeLocalToDate("2026-03-07T12:00", "America/New_York");
    const end = dateTimeLocalToDate("2026-03-08T12:00", "America/New_York");
    expect(start).not.toBeNull();
    expect(end).not.toBeNull();
    const diffHours = (end!.getTime() - start!.getTime()) / (60 * 60 * 1000);
    expect(diffHours).toBe(23);
  });
});

describe("formatElapsedTime", () => {
  it("formats durations as H:MM:SS like the API", () => {
    expect(formatElapsedTime(0)).toBe("0:00:00");
    expect(formatElapsedTime(5_999)).toBe("0:00:05");
    expect(formatElapsedTime(135_000)).toBe("0:02:15");
    expect(formatElapsedTime(3_909_000)).toBe("1:05:09");
  });

  it("clamps a negative duration to zero", () => {
    expect(formatElapsedTime(-4_000)).toBe("0:00:00");
  });

  it("shows zero for a non-finite duration", () => {
    expect(formatElapsedTime(Number.NaN)).toBe("0:00:00");
    expect(formatElapsedTime(Number.POSITIVE_INFINITY)).toBe("0:00:00");
  });
});

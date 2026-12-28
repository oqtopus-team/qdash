import { formatInTimeZone, fromZonedTime } from "date-fns-tz";

import { readRuntimeConfig } from "@/lib/runtimeConfig";

/** Time zone every date in the UI is shown in; also defines which calendar day a run belongs to. */
export const DEFAULT_TIMEZONE = readRuntimeConfig().timezone;
const ISO_DATETIME_WITHOUT_TIMEZONE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$/;
const DATETIME_LOCAL_PATTERN = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/;

export function normalizeUtcInput(utcString: string): string {
  if (ISO_DATETIME_WITHOUT_TIMEZONE.test(utcString)) {
    return `${utcString}Z`;
  }
  return utcString;
}

function parseUtcDate(utcString: string): Date {
  return new Date(normalizeUtcInput(utcString));
}

/** Unix time in ms of an API datetime, or `NaN` when it is missing or malformed. */
export function toTimestampMs(utcString: string | null | undefined): number {
  return utcString ? parseUtcDate(utcString).getTime() : Number.NaN;
}

/**
 * Format an elapsed duration as `H:MM:SS`, the format the API uses for `elapsed_time`.
 * Negative values, such as from clock skew between server and browser, and non-finite values
 * show as `0:00:00`.
 */
export function formatElapsedTime(elapsedMs: number): string {
  const totalSeconds = Number.isFinite(elapsedMs) ? Math.max(0, Math.floor(elapsedMs / 1000)) : 0;
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  return `${hours}:${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
}

export function dateToDateTimeLocal(date: Date, timezone: string = DEFAULT_TIMEZONE): string {
  return formatInTimeZone(date, timezone, "yyyy-MM-dd'T'HH:mm");
}

/**
 * Parse a `datetime-local` input value (wall-clock time in `timezone`) into the
 * real instant it represents.
 *
 * @param value - A string in `yyyy-MM-ddTHH:mm` format
 * @param timezone - The timezone the wall-clock value is expressed in (default: "Asia/Tokyo")
 * @returns The corresponding `Date`, or `null` if `value` is malformed or names a
 * calendar date/time that does not exist (e.g. "2026-02-30T00:00" or hour 24)
 */
export function dateTimeLocalToDate(
  value: string,
  timezone: string = DEFAULT_TIMEZONE,
): Date | null {
  const match = DATETIME_LOCAL_PATTERN.exec(value);
  if (!match) return null;
  const [, yearStr, monthStr, dayStr, hourStr, minuteStr] = match;
  const year = Number(yearStr);
  const month = Number(monthStr);
  const day = Number(dayStr);
  const hour = Number(hourStr);
  const minute = Number(minuteStr);
  const calendarCheck = new Date(Date.UTC(year, month - 1, day, hour, minute));
  const isValid =
    calendarCheck.getUTCFullYear() === year &&
    calendarCheck.getUTCMonth() === month - 1 &&
    calendarCheck.getUTCDate() === day &&
    calendarCheck.getUTCHours() === hour &&
    calendarCheck.getUTCMinutes() === minute;
  if (!isValid) return null;
  return fromZonedTime(value, timezone);
}

export function dateToDateInput(date: Date, timezone: string = DEFAULT_TIMEZONE): string {
  return formatInTimeZone(date, timezone, "yyyy-MM-dd");
}

export function dateToDateKey(date: Date, timezone: string = DEFAULT_TIMEZONE): string {
  return formatInTimeZone(date, timezone, "yyyyMMdd");
}

export function toDateTimeLocal(
  isoString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  if (!isoString) return "";
  if (isoString.includes("T")) {
    return formatInTimeZone(normalizeUtcInput(isoString), timezone, "yyyy-MM-dd'T'HH:mm");
  }
  return `${isoString}T00:00`;
}

export function toIsoSeconds(dt: string, timezone: string = DEFAULT_TIMEZONE): string {
  if (dt.length === 16) return `${dt}:00${getTimezoneOffsetString(timezone, dt)}`;
  return dt;
}

export function getTimezoneOffsetString(
  timezone: string = DEFAULT_TIMEZONE,
  referenceDate: Date | string = new Date(),
): string {
  const fmt = new Intl.DateTimeFormat("en-US", {
    timeZone: timezone,
    timeZoneName: "longOffset",
  });
  const part = fmt.formatToParts(new Date(referenceDate)).find((p) => p.type === "timeZoneName");
  const raw = part?.value ?? "GMT";
  if (raw === "GMT") return "+00:00";
  return raw.replace("GMT", "");
}

/**
 * Format a UTC datetime string to local timezone.
 *
 * @param utcString - ISO8601 datetime string (e.g., "2025-12-21T00:44:31+00:00")
 * @param format - Output format (default: "yyyy-MM-dd HH:mm:ss")
 * @param timezone - Target timezone (default: "Asia/Tokyo")
 * @returns Formatted datetime string or "-" if input is null/undefined
 */
export function formatDateTime(
  utcString: string | null | undefined,
  format: string = "yyyy-MM-dd HH:mm:ss",
  timezone: string = DEFAULT_TIMEZONE,
): string {
  if (!utcString) return "-";
  try {
    return formatInTimeZone(normalizeUtcInput(utcString), timezone, format);
  } catch {
    return utcString;
  }
}

/**
 * Format a UTC datetime string to date only.
 *
 * @param utcString - ISO8601 datetime string
 * @param timezone - Target timezone (default: "Asia/Tokyo")
 * @returns Formatted date string (yyyy-MM-dd) or "-" if input is null/undefined
 */
export function formatDate(
  utcString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  return formatDateTime(utcString, "yyyy-MM-dd", timezone);
}

/**
 * Format a UTC datetime string to time only.
 *
 * @param utcString - ISO8601 datetime string
 * @param timezone - Target timezone (default: "Asia/Tokyo")
 * @returns Formatted time string (HH:mm:ss) or "-" if input is null/undefined
 */
export function formatTime(
  utcString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  return formatDateTime(utcString, "HH:mm:ss", timezone);
}

/**
 * Format a UTC datetime string to a compact format.
 *
 * @param utcString - ISO8601 datetime string
 * @param timezone - Target timezone (default: "Asia/Tokyo")
 * @returns Formatted datetime string (MM/dd HH:mm) or "-" if input is null/undefined
 */
export function formatDateTimeCompact(
  utcString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  return formatDateTime(utcString, "MM/dd HH:mm", timezone);
}

/**
 * Format a UTC datetime string to relative time (e.g., "5m ago", "2h ago").
 *
 * @param utcString - ISO8601 datetime string
 * @param timezone - Target timezone (default: from env or "Asia/Tokyo")
 * @returns Relative time string or "" if input is null/undefined
 */
export function formatRelativeTime(
  utcString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  if (!utcString) return "";

  try {
    const diffMs = Date.now() - parseUtcDate(utcString).getTime();
    const diffMins = Math.floor(diffMs / (1000 * 60));
    const diffHours = Math.floor(diffMs / (1000 * 60 * 60));
    const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));

    if (diffMins < 1) return "just now";
    if (diffMins < 60) return `${diffMins}m ago`;
    if (diffHours < 24) return `${diffHours}h ago`;
    if (diffDays < 7) return `${diffDays}d ago`;

    // For older dates, show the formatted date
    return formatDateTime(utcString, "MM/dd", timezone);
  } catch {
    return "";
  }
}

/**
 * Format a future UTC datetime string relative to now (e.g., "in 5m", "in 2h", "in 3d").
 *
 * @param utcString - ISO8601 datetime string
 * @param timezone - Target timezone (default: from env or "Asia/Tokyo")
 * @returns Relative time string, "now" for times within the next minute or already past,
 *   or "" if input is null/undefined
 */
export function formatRelativeFutureTime(
  utcString: string | null | undefined,
  timezone: string = DEFAULT_TIMEZONE,
): string {
  if (!utcString) return "";

  try {
    const diffMs = parseUtcDate(utcString).getTime() - Date.now();
    const diffMins = Math.floor(diffMs / (1000 * 60));
    const diffHours = Math.floor(diffMs / (1000 * 60 * 60));
    const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));

    if (diffMins < 1) return "now";
    if (diffMins < 60) return `in ${diffMins}m`;
    if (diffHours < 24) return `in ${diffHours}h`;
    if (diffDays < 7) return `in ${diffDays}d`;

    // For later dates, show the formatted date
    return formatDateTime(utcString, "MM/dd", timezone);
  } catch {
    return "";
  }
}

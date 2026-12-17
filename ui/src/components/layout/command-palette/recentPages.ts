import {
  Atom,
  BookMarked,
  Bot,
  ClipboardCheck,
  ClipboardList,
  Code,
  Inbox,
  LayoutGrid,
  MessagesSquare,
  Target,
  Zap,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";

import { getNavigationSections } from "@/components/layout/navigation";

/**
 * The pages a user visited recently, kept in localStorage per project so the palette can offer
 * them again. Only routes with a readable label are kept; forms and the login page are not.
 */

const STORAGE_KEY = "qdash.commandPalette.recentPages";
export const MAX_RECENT_PAGES = 8;

/** Project IDs mapped to page paths, most recent first. */
type RecentPagesStore = Record<string, string[]>;

export interface RecentPage {
  href: string;
  label: string;
  /** Short context, such as the chip of a qubit or the area of a detail page. */
  hint: string;
  icon: LucideIcon;
}

type Descriptor = Omit<RecentPage, "href">;

const NAV_PAGES: ReadonlyMap<string, Descriptor> = new Map(
  getNavigationSections({ canEdit: true, isAdmin: true }).flatMap((section) =>
    section.items.map((item) => [
      item.href,
      { label: item.label, hint: section.label, icon: item.icon },
    ]),
  ),
);

/** Create forms hold unsaved input, so going back to one through history is not useful. */
const FORM_SEGMENTS = new Set(["new"]);

function decode(segment: string): string {
  try {
    return decodeURIComponent(segment);
  } catch {
    return segment;
  }
}

function detailDescriptor(segments: string[]): Descriptor | null {
  const [area, ...rest] = segments.map(decode);
  if (rest.length === 0 || FORM_SEGMENTS.has(rest[0])) return null;
  const [id] = rest;
  switch (area) {
    case "chip":
      if (rest.length === 3 && rest[1] === "qubit") {
        return { label: `Qubit Q${rest[2]}`, hint: id, icon: Atom };
      }
      return null;
    case "executions":
      return rest.length === 1 ? { label: `Execution ${id}`, hint: "Execution", icon: Zap } : null;
    case "execution":
      if (rest.length === 2) return { label: `Execution ${rest[1]}`, hint: id, icon: Zap };
      if (rest.length === 3 && rest[1] === "sessions") {
        return { label: `Session ${rest[2]}`, hint: id, icon: Zap };
      }
      return null;
    case "calibration-sessions":
      return rest.length === 1
        ? { label: `Calibration session ${id}`, hint: "Execution", icon: Target }
        : null;
    case "task-results":
      return rest.length === 1
        ? { label: `Task result ${id}`, hint: "Task Results", icon: ClipboardList }
        : null;
    case "workflow":
      return rest.length === 1 ? { label: `Workflow ${id}`, hint: "Workflow", icon: Code } : null;
    case "forum":
      if (rest.length === 1) return { label: `Thread ${id}`, hint: "Forum", icon: MessagesSquare };
      if (rest.length === 2 && id === "posts") {
        return { label: `Thread ${rest[1]}`, hint: "Forum", icon: MessagesSquare };
      }
      return null;
    case "knowledge":
      return rest.length === 1 ? { label: id, hint: "Knowledge", icon: BookMarked } : null;
    case "dashboards":
      return rest.length === 1
        ? { label: `Dashboard ${id}`, hint: "Dashboards", icon: LayoutGrid }
        : null;
    case "evaluations":
      return rest.length === 1 && id !== "compare"
        ? { label: `Evaluation ${id}`, hint: "AI Evaluations", icon: ClipboardCheck }
        : null;
    case "agent-sessions":
      return rest.length === 1 ? { label: `Agent session ${id}`, hint: "Agent", icon: Bot } : null;
    default:
      return null;
  }
}

/** The label of a page path, or null when the path is not worth remembering. */
export function describeRecentPage(href: string): RecentPage | null {
  const path = href.split(/[?#]/, 1)[0].replace(/\/+$/, "");
  const nav = NAV_PAGES.get(path);
  if (nav) return { href: path, ...nav };
  if (path === "/inbox") return { href: path, label: "Inbox", hint: "Inbox", icon: Inbox };
  const descriptor = detailDescriptor(path.split("/").filter(Boolean));
  return descriptor ? { href: path, ...descriptor } : null;
}

function projectKey(projectId: string | null): string {
  return projectId ?? "";
}

function parseStore(raw: string | null): RecentPagesStore {
  if (!raw) return {};
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) return {};
    const store: RecentPagesStore = {};
    for (const [key, value] of Object.entries(parsed)) {
      if (Array.isArray(value)) {
        store[key] = value.filter((href): href is string => typeof href === "string");
      }
    }
    return store;
  } catch {
    return {};
  }
}

const EMPTY_STORE: RecentPagesStore = {};
const listeners = new Set<() => void>();
let cachedRaw: string | null = null;
let cachedStore: RecentPagesStore = EMPTY_STORE;

function readRaw(): string | null {
  if (typeof window === "undefined") return null;
  try {
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

/** The stored history; the same object until the storage changes, as `useSyncExternalStore` needs. */
function readStore(): RecentPagesStore {
  const raw = readRaw();
  if (raw !== cachedRaw) {
    cachedRaw = raw;
    cachedStore = parseStore(raw);
  }
  return cachedStore;
}

function writeStore(store: RecentPagesStore): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
  } catch {
    // History is a convenience; a full or blocked storage only means it is not kept.
  }
  listeners.forEach((listener) => listener());
}

export function getRecentPagesSnapshot(): RecentPagesStore {
  return readStore();
}

export function getRecentPagesServerSnapshot(): RecentPagesStore {
  return EMPTY_STORE;
}

export function subscribeRecentPages(listener: () => void): () => void {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY || event.key === null) listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/** The project's history, most recent first, without paths that no longer have a label. */
export function recentPagesFor(store: RecentPagesStore, projectId: string | null): RecentPage[] {
  return (store[projectKey(projectId)] ?? []).flatMap((href) => {
    const page = describeRecentPage(href);
    return page ? [page] : [];
  });
}

/** Moves the page to the front of the project's history. */
export function recordRecentPage(href: string, projectId: string | null): void {
  if (typeof window === "undefined") return;
  const page = describeRecentPage(href);
  if (!page) return;
  const store = readStore();
  const key = projectKey(projectId);
  const previous = store[key] ?? [];
  if (previous[0] === page.href) return;
  const next = [page.href, ...previous.filter((entry) => entry !== page.href)].slice(
    0,
    MAX_RECENT_PAGES,
  );
  writeStore({ ...store, [key]: next });
}

export function clearRecentPages(projectId: string | null): void {
  if (typeof window === "undefined") return;
  const key = projectKey(projectId);
  writeStore(Object.fromEntries(Object.entries(readStore()).filter(([entry]) => entry !== key)));
}

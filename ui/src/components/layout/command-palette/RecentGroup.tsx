"use client";

import { Trash2 } from "lucide-react";
import { useEffect, useRef, useSyncExternalStore } from "react";

import { CommandGroup } from "@/components/ui/Command";

import { PaletteItem, type PaletteActions } from "./PaletteItem";
import {
  clearRecentPages,
  getRecentPagesServerSnapshot,
  getRecentPagesSnapshot,
  recentPagesFor,
  recordRecentPage,
  subscribeRecentPages,
} from "./recentPages";

/**
 * Adds each route the user opens to the project's history. The palette is mounted on every
 * signed-in page, so it records from there. A project switch on the same route is not a visit.
 */
export function useRecordRecentPage(pathname: string, projectId: string | null): void {
  const recordedPath = useRef<string | null>(null);
  useEffect(() => {
    if (projectId === null || recordedPath.current === pathname) return;
    recordedPath.current = pathname;
    recordRecentPage(pathname, projectId);
  }, [pathname, projectId]);
}

interface RecentGroupProps {
  pathname: string;
  projectId: string | null;
  actions: PaletteActions;
}

/** The project's recently visited pages, without the page the user is on. */
export function RecentGroup({ pathname, projectId, actions }: RecentGroupProps) {
  const store = useSyncExternalStore(
    subscribeRecentPages,
    getRecentPagesSnapshot,
    getRecentPagesServerSnapshot,
  );
  const pages = recentPagesFor(store, projectId).filter((page) => page.href !== pathname);
  if (pages.length === 0) return null;

  return (
    <CommandGroup heading="Recent">
      {pages.map((page) => (
        <PaletteItem
          key={page.href}
          value={`recent ${page.label} ${page.href}`}
          keywords={[page.hint]}
          icon={page.icon}
          label={page.label}
          hint={page.hint}
          onSelect={() => actions.openHref(page.href)}
        />
      ))}
      <PaletteItem
        value="Clear recent pages"
        keywords={["history", "recent", "forget"]}
        icon={Trash2}
        label="Clear recent pages"
        onSelect={() => clearRecentPages(projectId)}
      />
    </CommandGroup>
  );
}

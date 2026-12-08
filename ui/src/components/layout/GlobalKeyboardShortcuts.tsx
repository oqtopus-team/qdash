"use client";

import { useLocation, useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useProject } from "@/contexts/ProjectContext";
import { useSidebar } from "@/contexts/SidebarContext";
import { hasOpenModal, isEditableTarget } from "@/lib/utils/keyboard";

import { KeyboardShortcutsDialog } from "./KeyboardShortcutsDialog";
import {
  CHORD_TIMEOUT_MS,
  getNavigationShortcuts,
  subscribeOpenKeyboardShortcutsHelp,
} from "./keyboardShortcuts";

const MODIFIER_KEYS = new Set(["Shift", "Control", "Alt", "Meta", "CapsLock"]);

/**
 * App-wide single-key shortcuts: `?` for help, `[` for the sidebar, and `g` chords for
 * navigation. They stay inactive while the user types or while another dialog is open.
 */
export function GlobalKeyboardShortcuts() {
  const navigate = useNavigate();
  const pathname = useLocation({ select: (location) => location.pathname });
  const { canEdit } = useProject();
  const { toggleSidebar } = useSidebar();
  const [helpOpen, setHelpOpen] = useState(false);
  const [returnFocus, setReturnFocus] = useState<HTMLElement | null>(null);
  const [chordPending, setChordPending] = useState(false);
  // The keydown listener reads the chord through a ref so a second key pressed before React
  // re-renders still completes it.
  const chordPendingRef = useRef(false);
  const chordTimerRef = useRef<number | null>(null);
  const navigationShortcuts = useMemo(() => getNavigationShortcuts(canEdit), [canEdit]);

  const cancelChord = useCallback(() => {
    if (chordTimerRef.current !== null) {
      window.clearTimeout(chordTimerRef.current);
      chordTimerRef.current = null;
    }
    chordPendingRef.current = false;
    setChordPending(false);
  }, []);

  const startChord = useCallback(() => {
    cancelChord();
    chordPendingRef.current = true;
    setChordPending(true);
    chordTimerRef.current = window.setTimeout(cancelChord, CHORD_TIMEOUT_MS);
  }, [cancelChord]);

  const openHelp = useCallback((focusTarget: HTMLElement | null) => {
    setReturnFocus(focusTarget);
    setHelpOpen(true);
  }, []);

  // A chord started on one page must not navigate from the next one.
  useEffect(() => {
    cancelChord();
  }, [cancelChord, pathname]);

  useEffect(() => cancelChord, [cancelChord]);

  useEffect(() => subscribeOpenKeyboardShortcutsHelp(openHelp), [openHelp]);

  useEffect(() => {
    const isBlocked = () => isEditableTarget(document.activeElement) || hasOpenModal();

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.repeat) return;
      const hasModifier = event.ctrlKey || event.metaKey || event.altKey;

      if (chordPendingRef.current) {
        if (MODIFIER_KEYS.has(event.key)) return;
        cancelChord();
        if (event.key === "Escape" || hasModifier || isBlocked()) return;
        const destination = navigationShortcuts.find((shortcut) => shortcut.key === event.key);
        if (destination) {
          event.preventDefault();
          void navigate({ href: destination.href });
        }
        return;
      }

      if (hasModifier) return;
      // `?` also dismisses its own dialog, which would otherwise count as a blocking modal.
      if (event.key === "?" && helpOpen) {
        event.preventDefault();
        setHelpOpen(false);
        return;
      }
      if (isBlocked()) return;

      if (event.key === "?") {
        event.preventDefault();
        openHelp(document.activeElement instanceof HTMLElement ? document.activeElement : null);
      } else if (event.key === "[") {
        event.preventDefault();
        toggleSidebar();
      } else if (event.key === "g") {
        event.preventDefault();
        startChord();
      }
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [cancelChord, helpOpen, navigationShortcuts, openHelp, navigate, startChord, toggleSidebar]);

  return (
    <>
      <KeyboardShortcutsDialog
        open={helpOpen}
        onOpenChange={setHelpOpen}
        navigationShortcuts={navigationShortcuts}
        returnFocus={returnFocus}
      />
      {chordPending && (
        <div
          role="status"
          className="pointer-events-none fixed bottom-4 right-4 z-[1100] flex items-center gap-2 rounded-full border border-base-300 bg-base-200 px-3 py-1.5 text-sm text-base-content shadow-lg"
        >
          <kbd className="kbd kbd-sm">g</kbd>
          <span className="text-base-content/70">then key…</span>
        </div>
      )}
    </>
  );
}

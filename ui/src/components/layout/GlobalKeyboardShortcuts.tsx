import {
  getHotkeyManager,
  useFormatForDisplay,
  useHotkey,
  useHotkeyRegistrations,
  useHotkeys,
} from "@tanstack/react-hotkeys";
import { useLocation, useNavigate } from "@tanstack/react-router";
import { useCallback, useEffect, useMemo, useState } from "react";

import { useProject } from "@/contexts/ProjectContext";
import { useSidebar } from "@/contexts/SidebarContext";
import { appHotkeys } from "@/lib/appHotkeys";
import { isCharacterShortcutBlocked } from "@/lib/utils/keyboard";

import { KeyboardShortcutsDialog } from "./KeyboardShortcutsDialog";
import {
  getNavigationShortcuts,
  getUnavailableNavigationIds,
  subscribeOpenKeyboardShortcutsHelp,
} from "./keyboardShortcuts";

const isAllowed = () => !isCharacterShortcutBlocked();

function focusedElement(): HTMLElement | null {
  return document.activeElement instanceof HTMLElement ? document.activeElement : null;
}

/**
 * Shows which chord is waiting for its second key. It reads sequence progress from the hotkey
 * manager, which clears it on a non-matching key, after the sequence timeout, and on a route
 * change, so the pill never outlives the chord.
 */
function ChordPendingStatus() {
  const registrations = useHotkeyRegistrations();
  const formatForDisplay = useFormatForDisplay();
  const pending = registrations.find(
    (registration) =>
      registration.kind === "sequence" &&
      registration.matchedStepCount > 0 &&
      registration.options.meta?.group === "Navigation",
  );
  const isPending = pending !== undefined;

  // A blocked target skips the sequence instead of resetting it, so `g`, typing in a field, and
  // then `c` would still navigate. Focus moving into a field or modal, or a key pressed while
  // one owns the keyboard, ends the chord as the hand-written listener did.
  useEffect(() => {
    if (!isPending) return;
    const cancelIfBlocked = () => {
      if (isCharacterShortcutBlocked()) getHotkeyManager().resetSequenceProgress();
    };
    document.addEventListener("focusin", cancelIfBlocked, true);
    document.addEventListener("keydown", cancelIfBlocked, true);
    return () => {
      document.removeEventListener("focusin", cancelIfBlocked, true);
      document.removeEventListener("keydown", cancelIfBlocked, true);
    };
  }, [isPending]);

  if (pending?.kind !== "sequence") return null;
  return (
    <div
      role="status"
      className="pointer-events-none fixed bottom-4 right-4 z-[1100] flex items-center gap-2 rounded-full border border-base-300 bg-base-200 px-3 py-1.5 text-sm text-base-content shadow-lg"
    >
      <kbd className="kbd kbd-sm">
        {formatForDisplay(pending.hotkey.slice(0, pending.matchedStepCount))}
      </kbd>
      <span className="text-base-content/70">then key…</span>
    </div>
  );
}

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
  const navigationShortcuts = useMemo(() => getNavigationShortcuts(canEdit), [canEdit]);
  const unavailableIds = useMemo(() => getUnavailableNavigationIds(canEdit), [canEdit]);

  const openHelp = useCallback((focusTarget: HTMLElement | null) => {
    setReturnFocus(focusTarget);
    setHelpOpen(true);
  }, []);

  // A chord started on one page must not navigate from the next one.
  useEffect(() => {
    getHotkeyManager().resetSequenceProgress();
  }, [pathname]);

  useEffect(() => subscribeOpenKeyboardShortcutsHelp(openHelp), [openHelp]);

  useHotkey(
    appHotkeys["help.toggle"],
    () => {
      if (helpOpen) setHelpOpen(false);
      else openHelp(focusedElement());
    },
    // `?` also dismisses its own dialog, which would otherwise count as a blocking modal.
    { enabled: () => helpOpen || isAllowed() },
  );
  useHotkey(appHotkeys["sidebar.toggle"], toggleSidebar, { enabled: isAllowed });
  useHotkeys(
    navigationShortcuts.map((shortcut) => ({
      hotkey: appHotkeys[shortcut.id],
      callback: () => void navigate({ href: shortcut.href }),
    })),
    { enabled: isAllowed },
  );

  return (
    <>
      <KeyboardShortcutsDialog
        open={helpOpen}
        onOpenChange={setHelpOpen}
        unavailableIds={unavailableIds}
        returnFocus={returnFocus}
      />
      <ChordPendingStatus />
    </>
  );
}

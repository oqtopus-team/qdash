"use client";

import { CircleHelp, Search } from "lucide-react";
import { useLocation, useNavigate } from "@tanstack/react-router";
import type { KeyboardEvent as ReactKeyboardEvent, MouseEvent as ReactMouseEvent } from "react";
import { useEffect, useReducer, useRef, useState } from "react";

import { HelpView, ProjectsView, ThemeView } from "@/components/layout/command-palette/ChoiceViews";
import { CommandGroups } from "@/components/layout/command-palette/CommandGroups";
import { ItemsView } from "@/components/layout/command-palette/ItemsView";
import { PageContextGroups } from "@/components/layout/command-palette/PageContextGroups";
import { PaletteFooter, ScopeChips } from "@/components/layout/command-palette/PaletteChrome";
import { PaletteItem, type PaletteActions } from "@/components/layout/command-palette/PaletteItem";
import {
  initialPaletteState,
  pageScopeForPath,
  paletteReducer,
  type PageScope,
  type PaletteView,
} from "@/components/layout/command-palette/paletteState";
import { QubitJumpGroup } from "@/components/layout/command-palette/QubitJumpGroup";
import { parseQubitQuery } from "@/components/layout/command-palette/qubitJump";
import { RecentGroup, useRecordRecentPage } from "@/components/layout/command-palette/RecentGroup";
import { ResourcesView } from "@/components/layout/command-palette/ResourcesView";
import { openKeyboardShortcutsHelp } from "@/components/layout/keyboardShortcuts";
import { getNavigationSections } from "@/components/layout/navigation";
import {
  Command,
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandList,
} from "@/components/ui/Command";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { isMacPlatform } from "@/lib/utils/keyboard";

const VIEW_PLACEHOLDERS: Record<PaletteView, string> = {
  commands: "Search commands",
  resources: "Search workflows, tasks, knowledge, and dashboards",
  items: "Search threads, calibration sessions, and executions",
  projects: "Search projects",
  help: "Choose a search mode",
  theme: "Search themes",
};

function placeholderFor(view: PaletteView | null, pageScope: PageScope | null): string {
  if (view) return VIEW_PLACEHOLDERS[view];
  if (pageScope === "tasks") return "Search tasks or type a command";
  if (pageScope) return "Search metrics or type a command";
  return "Type a command or search, or ? for modes";
}

/**
 * The app-wide command palette. Ctrl/Cmd+K opens it with the current page's scope, and
 * Ctrl/Cmd+Shift+K opens it in command mode. In an empty input, a prefix character switches the
 * mode: `>` commands, `/` files, `#` items, `@` projects, and `?` lists the modes. Backspace in
 * an empty input removes the last scope, and Ctrl/Cmd+Backspace clears every scope and the text.
 */
export function GlobalCommandPalette() {
  const navigate = useNavigate();
  const pathname = useLocation({ select: (location) => location.pathname });
  const { user } = useAuth();
  const { canEdit, projectId, projects } = useProject();
  const [shortcut, setShortcut] = useState("Ctrl K");
  const [state, dispatch] = useReducer(paletteReducer, initialPaletteState);
  // Focus is inside the palette when it hands off to the shortcuts dialog, so remember what had
  // focus before the palette opened and pass that on as the dialog's return target.
  const openerRef = useRef<HTMLElement | null>(null);
  // cmdk's onSelect carries no event, so the modifier of the Enter press or click that selected
  // an item is recorded first and decides between navigating and opening a new tab.
  const newTabRef = useRef(false);

  const pageScope = state.pageScopeActive ? pageScopeForPath(pathname) : null;
  const view = state.stack[state.stack.length - 1] ?? null;
  const scoped = pageScope !== null || state.stack.length > 0;
  const sections = getNavigationSections({
    canEdit,
    isAdmin: user?.system_role === "admin",
  });
  const qubitId = parseQubitQuery(state.search);
  useRecordRecentPage(pathname, projectId);

  useEffect(() => {
    setShortcut(isMacPlatform() ? "⌘K" : "Ctrl K");
    const handleKeyDown = (event: KeyboardEvent) => {
      if (
        !(event.metaKey || event.ctrlKey) ||
        event.key.toLowerCase() !== "k" ||
        event.isComposing ||
        event.repeat ||
        event.altKey ||
        event.defaultPrevented
      ) {
        return;
      }
      event.preventDefault();
      const active = document.activeElement;
      if (active instanceof HTMLElement && !active.closest('[role="dialog"]')) {
        openerRef.current = active;
      }
      newTabRef.current = false;
      dispatch(event.shiftKey ? { type: "openCommands" } : { type: "toggle" });
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  // A modifier recorded for a selection that was not a link must not carry over to the next one.
  const closePalette = () => {
    newTabRef.current = false;
    dispatch({ type: "close" });
  };

  const actions: PaletteActions = {
    openHref: (href) => {
      const newTab = newTabRef.current;
      closePalette();
      if (newTab) window.open(href, "_blank", "noopener,noreferrer");
      else navigate({ href });
    },
    close: closePalette,
    enter: (next, options) => dispatch({ type: "enter", view: next, replace: options?.replace }),
  };

  const showKeyboardShortcuts = () => {
    closePalette();
    // Open after the palette has closed so its focus restore does not race the new dialog.
    const returnFocus = openerRef.current;
    window.setTimeout(() => openKeyboardShortcutsHelp(returnFocus), 0);
  };

  const handleKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    const withModifier = event.metaKey || event.ctrlKey;
    if (event.key === "Enter") {
      newTabRef.current = withModifier;
      return;
    }
    if (event.key !== "Backspace" || event.altKey || event.nativeEvent.isComposing) return;
    if (withModifier && (scoped || state.search !== "")) {
      event.preventDefault();
      dispatch({ type: "clear" });
    } else if (!withModifier && scoped && state.search === "") {
      event.preventDefault();
      dispatch({ type: "pop" });
    }
  };

  const handleClickCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
    newTabRef.current = event.metaKey || event.ctrlKey;
  };

  const renderView = () => {
    switch (view) {
      case "theme":
        return <ThemeView actions={actions} />;
      case "projects":
        return <ProjectsView actions={actions} />;
      case "help":
        return <HelpView actions={actions} />;
      case "resources":
        return <ResourcesView actions={actions} />;
      case "items":
        return <ItemsView search={state.search} actions={actions} />;
      case "commands":
        return (
          <CommandGroups
            pathname={pathname}
            actions={actions}
            onShowKeyboardShortcuts={showKeyboardShortcuts}
          />
        );
      case null:
        return (
          <>
            {qubitId !== null && (
              <QubitJumpGroup
                qubitId={qubitId}
                search={state.search}
                pathname={pathname}
                actions={actions}
              />
            )}
            {pageScope && <PageContextGroups scope={pageScope} actions={actions} />}
            <RecentGroup pathname={pathname} projectId={projectId} actions={actions} />
            <CommandGroups
              pathname={pathname}
              actions={actions}
              onShowKeyboardShortcuts={showKeyboardShortcuts}
            />
            {sections.map((section) => {
              const items = section.items.filter((item) => item.visible !== false);
              if (items.length === 0) return null;
              return (
                <CommandGroup key={section.label} heading={section.label}>
                  {items.map((item) => (
                    <PaletteItem
                      key={item.href}
                      value={item.label}
                      keywords={[item.href, section.label]}
                      icon={item.icon}
                      label={item.label}
                      onSelect={() => actions.openHref(item.href)}
                    />
                  ))}
                </CommandGroup>
              );
            })}
            <CommandGroup heading="Help">
              <PaletteItem
                value="Show search modes"
                keywords={["help", "prefix", "modes", "?"]}
                icon={CircleHelp}
                label="Show search modes"
                hint={<kbd className="kbd kbd-xs">?</kbd>}
                onSelect={() => actions.enter("help")}
              />
            </CommandGroup>
          </>
        );
    }
  };

  // Resource and item views load on demand and show their own loading and empty text.
  const ownsEmptyState = view === "resources" || view === "items";
  const emptyText =
    view === "projects" && projects.length <= 1
      ? "You belong to one project, so there is nothing to switch to"
      : "No matching results";

  return (
    <>
      <button
        type="button"
        onClick={(event) => {
          openerRef.current = event.currentTarget;
          newTabRef.current = false;
          dispatch({ type: "toggle" });
        }}
        className="btn btn-ghost btn-sm text-base-content/60"
        aria-label="Open navigation search"
      >
        <Search data-icon="inline-start" aria-hidden="true" />
        <span className="hidden sm:inline">Commands</span>
        <kbd className="hidden rounded border border-base-300 bg-base-200 px-1.5 py-0.5 text-xs font-normal md:inline">
          {shortcut}
        </kbd>
      </button>

      <CommandDialog
        open={state.open}
        onOpenChange={(next) => {
          if (!next) closePalette();
        }}
        title="Commands"
        description="Create workflows and threads, or search pages, actions, projects, and themes. Type > for commands, / for files, # for items, @ for projects, or ? for all modes. Use arrow keys to choose and Enter to run."
      >
        <Command
          loop
          label="QDash navigation"
          onKeyDown={handleKeyDown}
          onClickCapture={handleClickCapture}
        >
          <CommandInput
            value={state.search}
            onValueChange={(value) => dispatch({ type: "search", value })}
            placeholder={placeholderFor(view, pageScope)}
            prefix={
              <ScopeChips
                pageScope={pageScope}
                stack={state.stack}
                onRemovePageScope={() => dispatch({ type: "removePageScope" })}
                onTruncate={(length) => dispatch({ type: "truncate", length })}
              />
            }
          />
          <CommandList>
            {!ownsEmptyState && <CommandEmpty>{emptyText}</CommandEmpty>}
            {renderView()}
          </CommandList>
          <PaletteFooter scoped={scoped} inMode={view !== null} />
        </Command>
      </CommandDialog>
    </>
  );
}

"use client";

import {
  Bot,
  FolderKanban,
  Inbox,
  Keyboard,
  Link,
  MessageSquarePlus,
  Palette,
  SquarePen,
} from "lucide-react";

import { CommandGroup } from "@/components/ui/Command";
import { useToast } from "@/components/ui/Toast";
import { useChatDock } from "@/contexts/ChatDockContext";
import { useProject } from "@/contexts/ProjectContext";
import { copyText } from "@/lib/utils/clipboard";

import { PaletteItem, type PaletteActions } from "./PaletteItem";

/**
 * The new-thread form. From the forum list it carries the list filters, as the forum's own New
 * Thread button does, so the created thread links back to the same list.
 */
function newThreadHref(pathname: string): string {
  const listQuery = pathname === "/forum" ? window.location.search.replace(/^\?/, "") : "";
  return listQuery ? `/forum/new?from=${encodeURIComponent(listQuery)}` : "/forum/new";
}

interface CommandGroupsProps {
  pathname: string;
  actions: PaletteActions;
  onShowKeyboardShortcuts: () => void;
}

/**
 * Create and Actions groups, shared by the default list and the `>` command mode. A create
 * action only opens the existing form; nothing is saved until the user submits it there.
 */
export function CommandGroups({ pathname, actions, onShowKeyboardShortcuts }: CommandGroupsProps) {
  const { canEdit, projects } = useProject();
  const { openGeneralChat } = useChatDock();
  const toast = useToast();
  // The /chat page is the chat itself and hides the chat sidebar, so opening it there shows nothing.
  const isChatPage = pathname === "/chat";

  const copyPageLink = async () => {
    try {
      await copyText(window.location.href);
      actions.close();
      toast.success("Page link copied");
    } catch {
      toast.error("Could not copy the link. Please copy it from the address bar.");
    }
  };

  return (
    <>
      <CommandGroup heading="Create">
        {canEdit && (
          <PaletteItem
            value="Create new workflow"
            keywords={["flow", "new", "add", "editor", "ワークフロー", "作成"]}
            icon={SquarePen}
            label="Create new workflow"
            hint="Workflow"
            onSelect={() => actions.openHref("/workflow/new")}
          />
        )}
        <PaletteItem
          value="Create new thread"
          keywords={["forum", "post", "discussion", "new", "スレッド", "投稿", "作成"]}
          icon={MessageSquarePlus}
          label="Create new thread"
          hint="Forum"
          onSelect={() => actions.openHref(newThreadHref(pathname))}
        />
      </CommandGroup>
      <CommandGroup heading="Actions">
        {!isChatPage && (
          <PaletteItem
            value="Open agent chat"
            keywords={["agent", "chat", "ai", "ask", "assistant", "チャット", "エージェント"]}
            icon={Bot}
            label="Open agent chat"
            onSelect={() => {
              // Resumes the current general chat in the sidebar, or starts one, as the Ask Agent
              // tab does.
              actions.close();
              openGeneralChat();
            }}
          />
        )}
        <PaletteItem
          value="Open inbox"
          keywords={["notifications", "inbox", "mentions", "通知", "受信箱"]}
          icon={Inbox}
          label="Open inbox"
          onSelect={() => actions.openHref("/inbox")}
        />
        <PaletteItem
          value="Copy current page link"
          keywords={["url", "share", "clipboard", "リンク", "コピー", "共有"]}
          icon={Link}
          label="Copy current page link"
          onSelect={() => {
            void copyPageLink();
          }}
        />
        <PaletteItem
          value="Keyboard shortcuts"
          keywords={["keys", "hotkeys", "help", "ショートカット", "キーボード"]}
          icon={Keyboard}
          label="Keyboard shortcuts"
          onSelect={onShowKeyboardShortcuts}
        />
        <PaletteItem
          value="Change theme"
          keywords={["appearance", "color", "dark", "light", "テーマ", "外観"]}
          icon={Palette}
          label="Change theme…"
          onSelect={() => actions.enter("theme")}
        />
        {projects.length > 1 && (
          <PaletteItem
            value="Switch project"
            keywords={["project", "workspace", "プロジェクト", "切り替え"]}
            icon={FolderKanban}
            label="Switch project…"
            onSelect={() => actions.enter("projects")}
          />
        )}
      </CommandGroup>
    </>
  );
}

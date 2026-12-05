"use client";

import { Check, FolderKanban, Palette } from "lucide-react";

import { CommandGroup, CommandItem } from "@/components/ui/Command";
import { AVAILABLE_THEMES } from "@/constants/themes";
import { useProject } from "@/contexts/ProjectContext";
import { useTheme } from "@/contexts/ThemeContext";

import { PaletteItem, type PaletteActions } from "./PaletteItem";
import { PALETTE_MODES } from "./paletteState";

/** The theme subpage, opened from "Change theme…". */
export function ThemeView({ actions }: { actions: PaletteActions }) {
  const { theme, setTheme } = useTheme();

  return (
    <CommandGroup heading="Change theme">
      {AVAILABLE_THEMES.map((name) => (
        <CommandItem
          key={name}
          value={`Use ${name} theme`}
          keywords={["appearance", "color", "テーマ", "外観"]}
          onSelect={() => {
            setTheme(name);
            actions.close();
          }}
        >
          <Palette size={15} className="shrink-0 opacity-60" aria-hidden="true" />
          <span>Use {name} theme</span>
          {theme === name && <Check size={15} className="ml-auto" aria-label="Current theme" />}
        </CommandItem>
      ))}
    </CommandGroup>
  );
}

/**
 * The `@` mode: the project switcher. With a single project there is nothing to switch to, so it
 * renders no items and the palette shows the projects empty text instead.
 */
export function ProjectsView({ actions }: { actions: PaletteActions }) {
  const { projects, projectId, switchProject } = useProject();
  if (projects.length <= 1) return null;

  return (
    <CommandGroup heading="Switch project">
      {projects.map((project) => {
        const isCurrent = project.project_id === projectId;
        return (
          <PaletteItem
            key={project.project_id}
            value={`project ${project.project_id}`}
            keywords={[project.name, "switch", "プロジェクト", "切り替え"]}
            icon={FolderKanban}
            label={project.name}
            hint={isCurrent ? <span className="badge badge-ghost badge-sm">Current</span> : null}
            disabled={isCurrent}
            onSelect={() => {
              switchProject(project.project_id);
              actions.close();
            }}
          />
        );
      })}
    </CommandGroup>
  );
}

/** The `?` mode: the directory of prefixes. Choosing one replaces this mode with it. */
export function HelpView({ actions }: { actions: PaletteActions }) {
  return (
    <CommandGroup heading="Search modes">
      {PALETTE_MODES.filter((definition) => definition.mode !== "help").map((definition) => (
        <CommandItem
          key={definition.mode}
          value={`${definition.label} mode`}
          keywords={[definition.prefix, definition.description]}
          onSelect={() => actions.enter(definition.mode, { replace: true })}
        >
          <kbd className="kbd kbd-sm w-7 shrink-0">{definition.prefix}</kbd>
          <span className="flex min-w-0 flex-col">
            <span>{definition.label}</span>
            <span className="truncate text-xs text-base-content/60">{definition.description}</span>
          </span>
        </CommandItem>
      ))}
    </CommandGroup>
  );
}

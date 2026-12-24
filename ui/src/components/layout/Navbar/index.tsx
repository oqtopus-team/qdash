import { ChevronDown, Folder, FolderCog, FolderLock } from "lucide-react";
import { Suspense } from "react";

import { AppLink } from "@/components/ui/AppLink";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/DropdownMenu";
import { EnvironmentBadge } from "@/components/ui/EnvironmentBadge";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { useRuntimeConfig } from "@/contexts/RuntimeConfigContext";
import { GlobalCommandPalette } from "@/components/layout/GlobalCommandPalette";
import { GlobalExecutionIndicator } from "@/components/layout/GlobalExecutionIndicator";
import { NotificationsMenu } from "@/components/layout/NotificationsMenu";
import { canCreateProjects } from "@/lib/utils/projectAccess";

function ProjectSelector() {
  const { user } = useAuth();
  const { currentProject, projects, loading, switchProject } = useProject();
  const allowCreate = canCreateProjects(user);

  if (loading) {
    return (
      <div className="flex items-center gap-2">
        <span className="loading loading-spinner loading-sm"></span>
      </div>
    );
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" className="btn btn-ghost btn-sm">
          {currentProject ? (
            <Folder data-icon="inline-start" aria-hidden="true" />
          ) : (
            <FolderLock data-icon="inline-start" aria-hidden="true" />
          )}
          <span className="max-w-32 truncate">{currentProject?.name ?? "No projects"}</span>
          <ChevronDown data-icon="inline-end" aria-hidden="true" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="max-h-80 w-64">
        {projects.length === 0 && (
          <DropdownMenuLabel className="flex flex-col items-start gap-0.5 py-2">
            <span className="font-medium text-base-content">No projects available</span>
            <span className="font-normal text-base-content/60">
              {allowCreate
                ? "Create a project, or ask an owner for an invitation."
                : "Ask an owner or admin for an invitation."}
            </span>
          </DropdownMenuLabel>
        )}
        {projects.map((project) => (
          <DropdownMenuItem
            key={project.project_id}
            className={`flex-col items-start gap-0.5 ${
              currentProject?.project_id === project.project_id ? "bg-primary/10 text-primary" : ""
            }`}
            onSelect={() => switchProject(project.project_id)}
          >
            <span className="flex w-full items-center gap-2">
              <span className="font-medium truncate text-left">{project.name}</span>
              {project.project_id === user?.default_project_id && (
                <span className="badge badge-xs badge-outline shrink-0">Default</span>
              )}
            </span>
            {project.description && (
              <span className="text-xs opacity-60 truncate w-full text-left">
                {project.description}
              </span>
            )}
          </DropdownMenuItem>
        ))}
        <DropdownMenuSeparator />
        <DropdownMenuItem asChild>
          <AppLink href="/settings?tab=project">
            <FolderCog className="h-4 w-4" aria-hidden="true" />
            {allowCreate ? "New or manage projects" : "Manage projects"}
          </AppLink>
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function Navbar() {
  const { env } = useRuntimeConfig();

  return (
    <nav className="navbar z-20 min-h-14 w-full border-b border-base-300 bg-base-100/95 px-3 backdrop-blur-sm sm:px-4">
      <div className="flex flex-1 md:gap-1 lg:gap-2 items-center">
        <ProjectSelector />
        <EnvironmentBadge env={env} className="badge-sm sm:badge-md" />
        <Suspense fallback={null}>
          <GlobalCommandPalette />
        </Suspense>
        <div className="ml-auto flex items-center gap-1">
          <GlobalExecutionIndicator />
          <NotificationsMenu />
        </div>
      </div>
    </nav>
  );
}

import { AppLink } from "@/components/ui/AppLink";
import { useLocation, useMatches, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef } from "react";
import { FolderLock, FolderPlus, Settings, ShieldCheck } from "lucide-react";

import { GlobalKeyboardShortcuts } from "./GlobalKeyboardShortcuts";
import { Navbar } from "./Navbar";
import { Sidebar } from "./Sidebar";
import { AGENT_TAB_WIDTH, AgentDockSidebar, useAgentTabShown } from "./AgentDockSidebar";
import { MiniChatWindow } from "./MiniChatWindow";
import { MobileTabBar } from "./MobileTabBar";
import { DemoBanner } from "./DemoBanner";

import { ChatNotifier } from "@/features/chat/ChatNotifier";

import { FirstCalibrationBanner } from "@/features/first-calibration/FirstCalibrationBanner";
import { LazyFirstCalibrationCoachmarks } from "@/features/first-calibration/LazyFirstCalibrationCoachmarks";
import { useToast } from "@/components/ui/Toast";
import { SidebarProvider } from "@/contexts/SidebarContext";
import { ChatDockProvider } from "@/contexts/ChatDockContext";
import { AgentChatSessionProvider } from "@/contexts/AgentChatSessionContext";
import { useAuth } from "@/contexts/AuthContext";
import { useProject } from "@/contexts/ProjectContext";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { canCreateProjects } from "@/lib/utils/projectAccess";

interface AuthenticatedShellProps {
  children: React.ReactNode;
}

// Pages a signed-in user without project membership can still open.
const PROJECT_OPTIONAL_PATH_PREFIXES = ["/admin", "/settings"];

function ProjectAccessState() {
  const { user } = useAuth();
  const isAdmin = user?.system_role === "admin";
  const allowCreate = canCreateProjects(user);

  return (
    <div className="min-h-full flex items-center justify-center px-6 py-12">
      <div className="w-full max-w-xl text-center">
        <div className="mx-auto mb-5 flex h-14 w-14 items-center justify-center rounded-full bg-base-200 text-base-content/70">
          <FolderLock size={28} aria-hidden="true" />
        </div>
        <h1 className="text-xl font-medium text-base-content">No project access</h1>
        <p className="mt-3 text-sm leading-6 text-base-content/70">
          You are not a member of any project yet.{" "}
          {allowCreate
            ? "Create a project of your own, or ask a project owner to invite you"
            : "Ask a project owner or administrator to invite you"}{" "}
          before viewing measurement results, chips, workflows, or project discussions.
        </p>
        <div className="mt-6 flex flex-wrap justify-center gap-3">
          {allowCreate && (
            <AppLink href="/settings?tab=project" className="btn btn-primary">
              <FolderPlus data-icon="inline-start" aria-hidden="true" />
              Create a project
            </AppLink>
          )}
          {isAdmin && (
            <AppLink href="/admin" className="btn btn-primary">
              <ShieldCheck data-icon="inline-start" aria-hidden="true" />
              Open Admin
            </AppLink>
          )}
          <AppLink href="/settings" className="btn btn-outline">
            <Settings data-icon="inline-start" aria-hidden="true" />
            Open Settings
          </AppLink>
        </div>
      </div>
    </div>
  );
}

/**
 * The scrolling page area. While the Ask Agent tab floats over its right edge, it sets
 * `--agent-tab-inset`, the room the tab takes plus a small gap; PageContainer keeps its right
 * gutter at least that wide, so a control at the edge (a toolbar's Save) is not covered.
 */
function AppMain({ children }: { children: React.ReactNode }) {
  const tabShown = useAgentTabShown();
  return (
    <main
      className="flex-1 overflow-y-auto bg-base-100"
      style={
        tabShown
          ? { ["--agent-tab-inset" as string]: `calc(${AGENT_TAB_WIDTH} + 0.25rem)` }
          : undefined
      }
    >
      {children}
    </main>
  );
}

/**
 * The app chrome around every signed-in page: sidebar, navbar, mobile tab bar, the agent dock
 * and chat providers, the project-access state, and the forced password change. The `_auth`
 * route layout renders it; public pages such as login never mount it.
 */
export function AuthenticatedShell({ children }: AuthenticatedShellProps) {
  const pathname = useLocation({ select: (location) => location.pathname });
  // The URL changes before the outlet swaps pages. Remounting the outgoing page
  // can replay mount effects that navigate back to it (e.g. Metrics cooldown selection).
  const pageKey = useMatches({ select: (matches) => matches[matches.length - 1]?.pathname });
  const navigate = useNavigate();
  const toast = useToast();
  const { user, username } = useAuth();
  const { currentProject, projectId, loading: projectLoading, projects } = useProject();
  const isProjectOptionalPage = PROJECT_OPTIONAL_PATH_PREFIXES.some((prefix) =>
    pathname.startsWith(prefix),
  );
  const hasProjectAccess = projects.length > 0 && currentProject !== null;
  const showProjectAccessState = !isProjectOptionalPage && !projectLoading && !hasProjectAccess;

  // The path whose redirect was already announced, so an effect that runs again before the
  // navigation lands (StrictMode, a re-render) does not repeat the toast.
  const notifiedPathRef = useRef<string | null>(null);

  useEffect(() => {
    if (!user?.must_change_password || pathname === "/settings") {
      notifiedPathRef.current = null;
      return;
    }
    if (notifiedPathRef.current !== pathname) {
      notifiedPathRef.current = pathname;
      toast.warning("Please change your password before navigating to other pages.");
    }
    void navigate({ href: "/settings", replace: true });
  }, [pathname, navigate, toast, user?.must_change_password]);

  return (
    <SidebarProvider>
      <AgentChatSessionProvider
        owner={username ?? null}
        project={projectId ?? null}
        // The list is fetched when a chat surface opens, not on every page load.
        deferSessionList
      >
        <ChatDockProvider>
          <ChatNotifier owner={username ?? null} project={projectId ?? null} />
          <GlobalKeyboardShortcuts />
          {/* `h-dvh` tracks the visible viewport on mobile browsers, so the tab bar at the
              bottom of the column stays on screen; the side and top padding keep the
              chrome clear of display cutouts once the viewport extends under them. */}
          <div className="flex w-full h-dvh overflow-hidden pl-[env(safe-area-inset-left)] pr-[env(safe-area-inset-right)] pt-[env(safe-area-inset-top)]">
            <Sidebar />
            <div className="flex-1 flex flex-col h-full w-0 min-w-0 transition-[flex] duration-300 ease-in-out">
              {IS_DEMO_MODE && <DemoBanner />}
              <Navbar />
              {!showProjectAccessState && <FirstCalibrationBanner />}
              <AppMain>
                {/* Full height of the area under the navbar and the guide banner, so editor
                    pages can fill it with h-full; taller pages overflow and scroll in main. */}
                <div key={pageKey} className="page-transition h-full">
                  {showProjectAccessState ? <ProjectAccessState /> : children}
                </div>
              </AppMain>
              <MobileTabBar />
            </div>
            <AgentDockSidebar />
          </div>
          {!showProjectAccessState && <MiniChatWindow />}
          {!showProjectAccessState && <LazyFirstCalibrationCoachmarks />}
        </ChatDockProvider>
      </AgentChatSessionProvider>
    </SidebarProvider>
  );
}

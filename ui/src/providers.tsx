import { QueryClientProvider } from "@tanstack/react-query";
import type { QueryClient } from "@tanstack/react-query";
import { NuqsAdapter } from "nuqs/adapters/tanstack-router";

import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import { ThemeProvider } from "@/contexts/ThemeContext";

import { LinkHoverCardProvider } from "@/components/features/link-preview/LinkHoverCardProvider";
import { ToastContainer } from "@/components/ui/Toast";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { AuthProvider } from "@/contexts/AuthContext";
import { ProjectProvider } from "@/contexts/ProjectContext";
import { readRuntimeConfig } from "@/lib/runtimeConfig";

// Read once: /runtime-config.js runs before the app, and its settings hold for the page.
const runtimeConfig = readRuntimeConfig();

/** App-wide context for every route; rendered inside the router so nuqs can follow its URL. */
export function Providers({
  queryClient,
  children,
}: {
  queryClient: QueryClient;
  children: React.ReactNode;
}) {
  return (
    <RuntimeConfigProvider value={runtimeConfig}>
      <QueryClientProvider client={queryClient}>
        <NuqsAdapter>
          <AuthProvider>
            <ProjectProvider>
              <ThemeProvider>
                <TooltipProvider>
                  {/* Hover cards preview links in chat answers only; page navigation has none. */}
                  <LinkHoverCardProvider scope="chat">
                    {children}
                    <ToastContainer />
                  </LinkHoverCardProvider>
                </TooltipProvider>
              </ThemeProvider>
            </ProjectProvider>
          </AuthProvider>
        </NuqsAdapter>
      </QueryClientProvider>
    </RuntimeConfigProvider>
  );
}

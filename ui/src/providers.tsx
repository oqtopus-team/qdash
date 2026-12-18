import { QueryClientProvider } from "@tanstack/react-query";
import { LazyMotion, MotionConfig, domAnimation } from "motion/react";
import type { QueryClient } from "@tanstack/react-query";

import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import { ThemeProvider } from "@/contexts/ThemeContext";

import { LinkHoverCardProvider } from "@/features/link-preview/LinkHoverCardProvider";
import { ToastContainer } from "@/components/ui/Toast";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { AuthProvider } from "@/contexts/AuthContext";
import { ProjectProvider } from "@/contexts/ProjectContext";
import { readRuntimeConfig } from "@/lib/runtimeConfig";

// Read once: /runtime-config.js runs before the app, and its settings hold for the page.
const runtimeConfig = readRuntimeConfig();

/** App-wide context for every route; rendered inside the router so providers can read the URL. */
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
        <AuthProvider>
          <ProjectProvider>
            <ThemeProvider>
              {/* `m.*` components animate with the DOM animation features loaded here, and
                  every animation honors the operating system's reduced-motion setting. */}
              <LazyMotion features={domAnimation}>
                <MotionConfig reducedMotion="user">
                  <TooltipProvider>
                    {/* Hover cards preview links in chat answers only; page navigation has none. */}
                    <LinkHoverCardProvider scope="chat">
                      {children}
                      <ToastContainer />
                    </LinkHoverCardProvider>
                  </TooltipProvider>
                </MotionConfig>
              </LazyMotion>
            </ThemeProvider>
          </ProjectProvider>
        </AuthProvider>
      </QueryClientProvider>
    </RuntimeConfigProvider>
  );
}

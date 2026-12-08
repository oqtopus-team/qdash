"use client";

import { useState } from "react";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NuqsAdapter } from "nuqs/adapters/next/app";

import { AxiosProvider } from "@/contexts/AxiosContext";
import { RuntimeConfigProvider } from "@/contexts/RuntimeConfigContext";
import { ThemeProvider } from "@/contexts/ThemeContext";

import { LinkHoverCardProvider } from "@/components/features/link-preview/LinkHoverCardProvider";
import { ToastContainer } from "@/components/ui/Toast";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { AuthProvider } from "@/contexts/AuthContext";
import { ProjectProvider } from "@/contexts/ProjectContext";
import type { RuntimeConfig } from "@/lib/runtimeConfig";

export default function Providers({
  runtimeConfig,
  children,
}: {
  runtimeConfig: RuntimeConfig;
  children: React.ReactNode;
}) {
  // Short-lived cache: pages revisited and window refocus within 15 s reuse the data
  // already loaded; after that, refocus refreshes it.
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 15_000 },
        },
      }),
  );

  return (
    <RuntimeConfigProvider value={runtimeConfig}>
      <QueryClientProvider client={queryClient}>
        <NuqsAdapter>
          <AuthProvider>
            <AxiosProvider>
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
            </AxiosProvider>
          </AuthProvider>
        </NuqsAdapter>
      </QueryClientProvider>
    </RuntimeConfigProvider>
  );
}

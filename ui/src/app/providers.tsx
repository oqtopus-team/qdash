"use client";

import { useState } from "react";

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { NuqsAdapter } from "nuqs/adapters/next/app";

import { AxiosProvider } from "@/contexts/AxiosContext";
import { ThemeProvider } from "@/contexts/ThemeContext";

import { LinkHoverCardProvider } from "@/components/features/link-preview/LinkHoverCardProvider";
import { ToastContainer } from "@/components/ui/Toast";
import { TooltipProvider } from "@/components/ui/Tooltip";
import { AuthProvider } from "@/contexts/AuthContext";
import { ProjectProvider } from "@/contexts/ProjectContext";

export default function Providers({ children }: { children: React.ReactNode }) {
  // Short-lived cache: pages revisited within 15 s and window refocus reuse the
  // data already loaded instead of refetching it.
  const [queryClient] = useState(
    () =>
      new QueryClient({
        defaultOptions: {
          queries: { staleTime: 15_000, refetchOnWindowFocus: false },
        },
      }),
  );

  return (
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
  );
}

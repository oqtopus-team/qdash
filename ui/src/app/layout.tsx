import "./globals.css";
import type { Viewport } from "next";
import { GeistMono } from "geist/font/mono";
import { GeistSans } from "geist/font/sans";
import { connection } from "next/server";
import NextTopLoader from "nextjs-toploader";
import Providers from "./providers";

import { AppLayout } from "@/components/layout/AppLayout";
import { readRuntimeConfig } from "@/lib/runtimeConfig";

export const metadata = {
  title: "QDash",
  description: "Quantum Dashboard",
  icons: {
    icon: "/favicon.png",
  },
};

// `viewport-fit=cover` exposes the safe-area insets that the app chrome and the
// mobile tab bar pad themselves by.
export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
};

export default async function RootLayout({ children }: { children: React.ReactNode }) {
  // Render per request so ENV and DEFAULT_THEME come from the running container,
  // not from the environment of `next build`.
  await connection();
  const runtimeConfig = readRuntimeConfig();

  return (
    <html lang="en" className={`${GeistSans.variable} ${GeistMono.variable}`}>
      <body suppressHydrationWarning>
        {/* The bar follows the active theme's primary color; surfaces stay flat, so no glow. */}
        <NextTopLoader color="var(--color-primary)" height={3} showSpinner={false} shadow={false} />
        <Providers runtimeConfig={runtimeConfig}>
          <AppLayout>{children}</AppLayout>
        </Providers>
      </body>
    </html>
  );
}

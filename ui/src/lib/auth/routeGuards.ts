import { redirect } from "@tanstack/react-router";

import { getAccessToken } from "@/lib/auth/session";

/** Route guard for pages that need a session: a signed-out visitor goes to the login page. */
export function requireSession(): void {
  if (!getAccessToken()) {
    throw redirect({ to: "/login" });
  }
}

/** Route guard for the login page: a signed-in user goes to the same landing page as "/". */
export function redirectSignedInUser(): void {
  if (getAccessToken()) {
    throw redirect({ to: "/home" });
  }
}

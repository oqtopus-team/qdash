import type { ReactNode } from "react";
import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { useRouter } from "@tanstack/react-router";

import type { User } from "@/schemas";

import { useGetCurrentUser, useLogin, useLogout } from "@/client/auth/auth";
import { startAvatarSpecSession } from "@/lib/avatar/avatarSpecs";
import { useToast } from "@/components/ui/Toast";
import { IS_DEMO_MODE } from "@/lib/demo/demoMode";
import { getAccessToken } from "@/lib/auth/session";
import { forgetChatTabState } from "@/lib/agentChat/agentTurnStore";
import { getApiErrorStatus, isApiCancellation } from "@/lib/utils/apiError";

interface AuthContextType {
  user: User | null;
  username: string | null;
  accessToken: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
  /** True until the provider has read the session cookie. */
  loading: boolean;
  /**
   * True while a signed-in session waits for its user (`/auth/me`). False once the user is
   * known or the request has failed, so callers can stop waiting for it.
   */
  userLoading: boolean;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

function isAuthenticationError(error: unknown): boolean {
  const status = getApiErrorStatus(error);
  return status === 401 || status === 403;
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const router = useRouter();
  const toast = useToast();
  const [user, setUser] = useState<User | null>(null);
  const [username, setUsername] = useState<string | null>(null);
  const [accessToken, setAccessToken] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // Save authentication info
  const saveAuth = useCallback((token: string, user: string) => {
    const maxAge = 365 * 24 * 60 * 60; // 1 year (long-term token)
    document.cookie = `access_token=${encodeURIComponent(token)}; path=/; max-age=${maxAge}; SameSite=Lax`;
    setAccessToken(token);
    setUsername(user);
  }, []);

  // Remove authentication info
  const removeAuth = useCallback(() => {
    document.cookie = "access_token=; path=/; expires=Thu, 01 Jan 1970 00:00:00 GMT; SameSite=Lax";
    // What the chat kept in this tab (running turns, unresolved steers) goes with the
    // sign-in, before the page leaves: nothing of it is restored for the next one.
    forgetChatTabState();
    setAccessToken(null);
    setUsername(null);
  }, []);

  // The mutation result objects change on every render; their functions do not. Depending only
  // on the functions keeps login, logout, and the provider value stable.
  const { mutateAsync: loginAsync, reset: resetLogin } = useLogin();
  const { mutateAsync: logoutAsync, reset: resetLogout } = useLogout();

  // Get user info
  const { data: userData, error: userError } = useGetCurrentUser({
    query: {
      enabled: !!accessToken,
      retry: false,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
      staleTime: 5 * 60 * 1000,
    },
  });

  // Update user info
  useEffect(() => {
    if (userData?.data) {
      setUser(userData.data);
      setUsername(userData.data.username);
    }
  }, [userData]);

  // Handle errors
  useEffect(() => {
    if (userError) {
      if (isApiCancellation(userError)) {
        return;
      }
      console.error("Failed to fetch user info:", userError);
      if (isAuthenticationError(userError)) {
        removeAuth();
        setUser(null);
        // The saved token is stale: sign in again instead of staying on a page that cannot load.
        if (router.state.location.pathname !== "/login") {
          void router.navigate({ to: "/login", replace: true });
        }
      }
    }
  }, [userError, removeAuth, router]);

  // Avatar specs are cached per session; a new token must not see the previous session's.
  useEffect(() => {
    startAvatarSpecSession(accessToken !== null);
  }, [accessToken]);

  // Initialization
  useEffect(() => {
    const token = getAccessToken();

    if (token) {
      setAccessToken(token);
    }
    setLoading(false);
  }, [removeAuth]);

  // The cookie is shared by every tab: follow a sign-out, or another sign-in, made in one of them.
  // `ProjectProvider` drops what the previous session loaded, `/auth/me` included.
  useEffect(() => {
    if (loading) return;
    const followCookie = () => {
      const token = getAccessToken();
      if (token === accessToken) return;
      forgetChatTabState();
      setUser(null);
      setUsername(null);
      setAccessToken(token);
      if (!token && router.state.location.pathname !== "/login") {
        void router.navigate({ to: "/login", replace: true });
      }
    };
    window.addEventListener("focus", followCookie);
    document.addEventListener("visibilitychange", followCookie);
    return () => {
      window.removeEventListener("focus", followCookie);
      document.removeEventListener("visibilitychange", followCookie);
    };
  }, [accessToken, loading, router]);

  const login = useCallback(
    async (username: string, password: string) => {
      try {
        setLoading(true); // Start loading
        const response = await loginAsync({
          data: {
            username,
            password,
          },
        });

        // Save auth info (access_token and username)
        saveAuth(response.data.access_token, response.data.username);
      } catch (error) {
        console.error("Login failed:", error);
        // Clear auth info
        removeAuth();
        setUser(null);
        throw error;
      } finally {
        setLoading(false); // End loading
      }
    },
    [loginAsync, saveAuth, removeAuth],
  );

  const logout = useCallback(async () => {
    if (IS_DEMO_MODE) {
      toast.info("The demo has no accounts, so you stay signed in.", { id: "demo-logout" });
      return;
    }
    try {
      // Call logout API first
      await logoutAsync();
      // Clear cache
      await Promise.all([resetLogin(), resetLogout()]);
      // Clear state
      setUser(null);
      removeAuth();
      // A full page load to the login page drops everything the session cached in memory.
      window.location.href = "/login";
    } catch (error) {
      console.error("Logout failed:", error);
      // Same handling on error
      setUser(null);
      removeAuth();
      window.location.href = "/login";
    }
  }, [logoutAsync, removeAuth, resetLogin, resetLogout, toast]);

  // The user is stored by an effect after the answer arrives, so it is still loading until then.
  const userLoading = !!accessToken && user === null && !userError;

  const value = useMemo<AuthContextType>(
    () => ({ user, username, accessToken, login, logout, loading, userLoading }),
    [user, username, accessToken, login, logout, loading, userLoading],
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}

/** The session, or undefined outside an `AuthProvider`, as in a unit test of one view. */
export function useAuthOptional(): AuthContextType | undefined {
  return useContext(AuthContext);
}

"use client";

import type { ReactNode } from "react";
import { createContext, useCallback, useContext, useState, useEffect } from "react";
import Axios from "axios";

import type { User } from "@/schemas";

import { useGetCurrentUser, useLogin, useLogout } from "@/client/auth/auth";
import { startAvatarSpecSession } from "@/lib/avatar/avatarSpecs";
import { getAccessToken } from "@/lib/auth/session";
import { forgetChatTabState } from "@/lib/agentChat/agentTurnStore";

interface AuthContextType {
  user: User | null;
  username: string | null;
  accessToken: string | null;
  login: (username: string, password: string) => Promise<void>;
  logout: () => void;
  loading: boolean;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

function isAuthenticationError(error: unknown): boolean {
  if (!Axios.isAxiosError(error)) {
    return false;
  }
  const status = error.response?.status;
  return status === 401 || status === 403;
}

function isRequestCancellation(error: unknown): boolean {
  return Axios.isCancel(error) || (Axios.isAxiosError(error) && error.code === "ERR_CANCELED");
}

export function AuthProvider({ children }: { children: ReactNode }) {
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

  // Login mutation
  const loginMutation = useLogin();

  // Logout mutation
  const logoutMutation = useLogout();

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
      if (isRequestCancellation(userError)) {
        return;
      }
      console.error("Failed to fetch user info:", userError);
      if (isAuthenticationError(userError)) {
        removeAuth();
        setUser(null);
      }
    }
  }, [userError, removeAuth]);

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

  const login = useCallback(
    async (username: string, password: string) => {
      try {
        setLoading(true); // Start loading
        const response = await loginMutation.mutateAsync({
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
    [loginMutation, saveAuth, removeAuth],
  );

  const logout = useCallback(async () => {
    try {
      // Call logout API first
      await logoutMutation.mutateAsync();
      // Clear cache
      await Promise.all([loginMutation.reset(), logoutMutation.reset()]);
      // Clear state
      setUser(null);
      // Remove auth info (middleware will handle redirect automatically)
      removeAuth();
      // Explicitly navigate to login page
      window.location.href = "/login";
    } catch (error) {
      console.error("Logout failed:", error);
      // Same handling on error
      setUser(null);
      removeAuth();
      window.location.href = "/login";
    }
  }, [logoutMutation, removeAuth, loginMutation]);

  return (
    <AuthContext.Provider value={{ user, username, accessToken, login, logout, loading }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (context === undefined) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}

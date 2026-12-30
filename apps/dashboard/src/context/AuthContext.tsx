"use client";

import React, { createContext, useContext, useState, useEffect, useCallback } from "react";
import { useRouter } from "next/navigation";
import { authApi } from "@/lib/api/authApi";
import { tokenStorage } from "@/lib/auth/tokenStorage";
import { ENV } from "@/lib/config/env";
import { CurrentUserResponse, UserOrgMembership } from "@/types/backend";

interface AuthContextType {
  user: CurrentUserResponse | null;
  token: string | null;
  activeOrg: UserOrgMembership | null;
  organizations: UserOrgMembership[];
  isLoading: boolean;
  isAuthenticated: boolean;
  login: (email: string, password?: string) => Promise<void>;
  logout: () => void;
  switchOrganization: (orgId: string) => void;
  refreshUser: () => Promise<void>;
}

const AuthContext = createContext<AuthContextType | undefined>(undefined);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const [user, setUser] = useState<CurrentUserResponse | null>(null);
  const [token, setToken] = useState<string | null>(null);
  const [activeOrg, setActiveOrg] = useState<UserOrgMembership | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);

  // Initialize session from server session cookie
  const initSession = useCallback(async () => {
    if (typeof window === "undefined") {
      setIsLoading(false);
      return;
    }

    try {
      const sessionRes = await fetch("/api/auth/session");
      const sessionData = await sessionRes.json();

      if (!sessionData.authenticated) {
        setUser(null);
        setToken(null);
        setActiveOrg(null);
        setIsLoading(false);
        return;
      }

      setToken("session-active");

      let currentUser: CurrentUserResponse | null = sessionData.user;
      if (!currentUser) {
        currentUser = await authApi.getCurrentUser();
      }

      setUser(currentUser);

      const rawOrgs = currentUser?.organizations || [];
      const orgs = rawOrgs.map((o) => ({ ...o, id: o.organization_id }));
      const storedOrgId = localStorage.getItem(ENV.ORG_ID_KEY);

      let matchedOrg: UserOrgMembership | null = null;
      if (storedOrgId) {
        matchedOrg = orgs.find((o) => o.organization_id === storedOrgId || o.id === storedOrgId) || null;
      }
      if (!matchedOrg && orgs.length > 0) {
        matchedOrg = orgs[0];
        localStorage.setItem(ENV.ORG_ID_KEY, matchedOrg.organization_id);
      }

      setActiveOrg(matchedOrg);
    } catch (err) {
      console.warn("[Auth] Failed to initialize user session:", err);
      setUser(null);
      setToken(null);
      setActiveOrg(null);
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(() => {
      void initSession();
    }, 0);
    return () => clearTimeout(timer);
  }, [initSession]);

  const login = async (email: string, password?: string) => {
    setIsLoading(true);
    try {
      const { user: newUser } = await authApi.login(email, password);
      setToken("session-active");
      setUser(newUser);

      const orgs = (newUser.organizations || []).map((o) => ({ ...o, id: o.organization_id }));
      const primaryOrg = orgs[0] || null;
      setActiveOrg(primaryOrg);

      if (primaryOrg && typeof window !== "undefined") {
        localStorage.setItem(ENV.ORG_ID_KEY, primaryOrg.organization_id);
      }
    } finally {
      setIsLoading(false);
    }
  };

  const logout = () => {
    authApi.logout();
    setUser(null);
    setToken(null);
    setActiveOrg(null);
    router.push("/login");
  };

  const switchOrganization = (orgId: string) => {
    if (!user) return;
    const matched = user.organizations.find((o) => o.organization_id === orgId);
    if (matched) {
      setActiveOrg(matched);
      if (typeof window !== "undefined") {
        localStorage.setItem(ENV.ORG_ID_KEY, matched.organization_id);
      }
    }
  };

  const refreshUser = async () => {
    await initSession();
  };

  return (
    <AuthContext.Provider
      value={{
        user,
        token,
        activeOrg,
        organizations: user?.organizations || [],
        isLoading,
        isAuthenticated: !!token && !!user,
        login,
        logout,
        switchOrganization,
        refreshUser,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error("useAuth must be used within an AuthProvider");
  }
  return context;
}

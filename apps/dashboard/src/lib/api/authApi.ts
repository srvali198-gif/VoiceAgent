import { apiClient } from "./client";
import { ENV } from "@/lib/config/env";
import { tokenStorage } from "@/lib/auth/tokenStorage";
import { CurrentUserResponse, SuccessResponse } from "@/types/backend";

export const authApi = {
  /**
   * Fetch current authenticated user's profile and active organization memberships.
   * Endpoint: GET /api/v1/me (routed via same-origin Next.js BFF proxy)
   */
  getCurrentUser: async (): Promise<CurrentUserResponse> => {
    const res = await apiClient.get<SuccessResponse<CurrentUserResponse>>("/me");
    return res.data;
  },

  /**
   * Authenticate user session via Supabase Auth GoTrue provider.
   * In the BFF architecture, all tokens are set strictly into HttpOnly cookies.
   * ZERO tokens appear in browser JavaScript or localStorage.
   */
  login: async (
    email: string,
    password?: string
  ): Promise<{ user: CurrentUserResponse }> => {
    if (!email || !email.trim()) {
      throw new Error("Valid work email is required.");
    }

    if (!password) {
      throw new Error("Password is required for authentication.");
    }

    const cleanEmail = email.trim().toLowerCase();

    // Authenticate via secure Next.js server route that establishes HttpOnly session cookie
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: cleanEmail, password }),
    });

    const data = await res.json();
    if (!res.ok || !data.success) {
      throw new Error(
        data.message || "Authentication failed. Invalid email or password."
      );
    }

    // Retrieve user identity and active tenant memberships via BFF proxy
    const user = await authApi.getCurrentUser();
    if (typeof window !== "undefined") {
      try {
        localStorage.setItem(ENV.USER_KEY, JSON.stringify(user));
        if (user.organizations && user.organizations.length > 0) {
          localStorage.setItem(
            ENV.ORG_ID_KEY,
            user.organizations[0].organization_id
          );
        }
      } catch {
        // storage disabled or full
      }
    }

    return { user };
  },

  /**
   * Create an account via the server route /api/auth/signup (Supabase Auth).
   * session=true: signed in already (cookies set), load the user with refreshUser().
   * session=false: a confirmation email was sent; show `message` and let the user log in later.
   */
  signup: async (input: {
    email: string;
    password: string;
    fullName: string;
    workspaceName?: string;
    agentUseCase?: string;
    primaryLanguage?: string;
  }): Promise<{ session: boolean; message?: string }> => {
    const res = await fetch("/api/auth/signup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        email: input.email.trim().toLowerCase(),
        password: input.password,
        full_name: input.fullName.trim(),
        workspace_name: input.workspaceName?.trim() || "",
        agent_use_case: input.agentUseCase || "",
        primary_language: input.primaryLanguage || "",
      }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.message || "Registration failed. Please try again.");
    }
    return { session: !!data.session, message: data.message };
  },

  /**
   * Ask Supabase to email a password-reset link. Returns the message to show the user.
   */
  recoverPassword: async (email: string): Promise<string> => {
    const res = await fetch("/api/auth/recover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: email.trim().toLowerCase() }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.success) {
      throw new Error(data.message || "Could not send the reset email. Please try again.");
    }
    return data.message;
  },

  /**
   * Log out current user and clear all server session cookies.
   */
  logout: async (): Promise<void> => {
    try {
      await fetch("/api/auth/logout", { method: "POST" });
    } catch {
      // offline logout
    }

    tokenStorage.clearToken();
    if (typeof window !== "undefined") {
      try {
        localStorage.removeItem(ENV.ORG_ID_KEY);
        localStorage.removeItem(ENV.USER_KEY);
        localStorage.removeItem("swaram_calls");
        localStorage.removeItem("swaram_agents");
      } catch {
        // storage error
      }
    }
  },
};

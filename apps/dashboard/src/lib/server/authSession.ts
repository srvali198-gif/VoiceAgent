import type { NextRequest } from "next/server";

/**
 * Shared helpers for the server-side auth routes (login, signup, recover, logout, session).
 */

/** Public site address used in Supabase email links (confirmation, password reset). */
export const SITE_URL: string = (process.env.PUBLIC_SITE_URL || "https://callwise.in").replace(/\/+$/, "");

const BACKEND_INTERNAL_URL = (
  process.env.BACKEND_INTERNAL_URL ||
  process.env.INTERNAL_API_BASE_URL ||
  "http://127.0.0.1:8001/api/v1"
).replace(/\/+$/, "");

/**
 * True when the browser reached us over HTTPS (directly or through nginx/Cloudflare).
 * Cookies are marked Secure only then: browsers drop Secure cookies on plain http,
 * which would make login impossible on http://<server-ip>.
 */
export function isSecureRequest(req: NextRequest): boolean {
  const forwarded = (req.headers.get("x-forwarded-proto") || "").split(",")[0].trim().toLowerCase();
  return forwarded === "https" || req.nextUrl.protocol === "https:";
}

/** Set-Cookie values for a new Supabase session. */
export function sessionCookies(
  accessToken: string,
  refreshToken: string | null | undefined,
  expiresIn: number | undefined,
  secure: boolean
): string[] {
  const flags = ["Path=/", "HttpOnly", "SameSite=Lax", ...(secure ? ["Secure"] : [])];
  const cookies = [[`swaram_session=${accessToken}`, ...flags, `Max-Age=${expiresIn || 3600}`].join("; ")];
  if (refreshToken) {
    cookies.push([`swaram_refresh=${refreshToken}`, ...flags, `Max-Age=${60 * 60 * 24 * 30}`].join("; "));
  }
  return cookies;
}

/** Origin / Referer must match Host for state-changing auth requests (CSRF defense). */
export function validateCsrf(req: NextRequest): boolean {
  const host = req.headers.get("x-forwarded-host") || req.headers.get("host") || "";
  const rawHost = req.headers.get("host") || "";
  for (const header of ["origin", "referer"]) {
    const value = req.headers.get(header);
    if (!value) continue;
    try {
      const h = new URL(value).host;
      return h === host || h === rawHost;
    } catch {
      return false;
    }
  }
  return process.env.NODE_ENV !== "production" && (host.includes("localhost") || rawHost.includes("localhost"));
}

export function supabaseErrorMessage(data: Record<string, unknown> | null, fallback: string): string {
  const msg = data && (data.msg || data.error_description || data.message || data.error);
  return typeof msg === "string" && msg ? msg : fallback;
}

function slugify(name: string): string {
  const base = name
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 80);
  const suffix = Math.random().toString(16).slice(2, 8);
  return `${base.length >= 2 ? base : "workspace"}-${suffix}`;
}

interface SupabaseUser {
  id: string;
  email?: string;
  user_metadata?: Record<string, unknown>;
}

/**
 * Give a freshly signed-in user their first workspace (organization) if they have none.
 * The workspace name comes from the sign-up form (user_metadata.workspace_name, or the name
 * typed before "Continue with Google"), else "<Full Name>'s Workspace". The
 * backend's POST /organizations makes the user its owner and starts a trial subscription.
 * Best effort: a failure is logged and never blocks the login itself.
 */
export async function ensureWorkspace(
  accessToken: string,
  user: SupabaseUser,
  preferredName = ""
): Promise<void> {
  const meta = user.user_metadata || {};
  // preferredName: workspace typed on the sign-up form before "Continue with Google".
  const workspaceName =
    preferredName.trim() || (typeof meta.workspace_name === "string" ? meta.workspace_name.trim() : "");
  // Google accounts carry full_name (and name) in user_metadata.
  const metaName = typeof meta.full_name === "string" ? meta.full_name : typeof meta.name === "string" ? meta.name : "";
  const fullName = metaName.trim();
  // Users added in the Supabase dashboard have no sign-up metadata: name it after them.
  const owner = fullName || (user.email || "").split("@")[0];
  const name = (workspaceName || (owner ? `${owner}'s Workspace` : "")).slice(0, 255);
  if (name.length < 2) return;

  const headers = { Authorization: `Bearer ${accessToken}`, "Content-Type": "application/json" };
  try {
    const list = await fetch(`${BACKEND_INTERNAL_URL}/organizations`, { headers, cache: "no-store" });
    if (!list.ok) {
      console.warn(`[auth] workspace check failed: backend answered ${list.status}`);
      return;
    }
    const existing = (await list.json())?.data;
    if (Array.isArray(existing) && existing.length > 0) return;

    const created = await fetch(`${BACKEND_INTERNAL_URL}/organizations`, {
      method: "POST",
      headers,
      body: JSON.stringify({
        name,
        slug: slugify(name),
        institution_type: "other", // DB check allows school/college/.../other only
        primary_contact_name: fullName || null,
        primary_contact_email: user.email || null,
      }),
    });
    if (!created.ok) {
      console.warn(`[auth] workspace creation failed: backend answered ${created.status}`);
    }
  } catch (err) {
    console.warn("[auth] workspace creation failed:", err instanceof Error ? err.message : "unknown error");
  }
}

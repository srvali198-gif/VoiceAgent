/**
 * "Continue with Google" through Supabase Auth, using the PKCE flow on the server.
 *
 * 1. GET /api/auth/google       makes a PKCE verifier, keeps it in a short-lived HttpOnly
 *                               cookie and sends the browser to Supabase /auth/v1/authorize.
 * 2. Google -> Supabase         Supabase handles the Google callback and sends the browser to
 *                               /api/auth/callback?code=... on this site.
 * 3. GET /api/auth/callback     swaps code + verifier for a Supabase session, creates the
 *                               user's workspace if they have none, sets the same HttpOnly
 *                               session cookies as the password login and opens /dashboard.
 *
 * No Google secret lives here: the Google client ID and secret are entered only in the
 * Supabase dashboard (Authentication -> Sign In / Providers -> Google).
 *
 * This file has no Next.js imports so the unit tests can load it directly.
 */

export const OAUTH_VERIFIER_COOKIE = "swaram_oauth_verifier";
export const OAUTH_WORKSPACE_COOKIE = "swaram_oauth_workspace";
/** Ten minutes to finish the Google screen; the cookies are useless after that. */
export const OAUTH_COOKIE_MAX_AGE = 600;
export const OAUTH_CALLBACK_PATH = "/api/auth/callback";

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const b of bytes) binary += String.fromCharCode(b);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

/** RFC 7636 code verifier: 43+ chars of [A-Za-z0-9-_] from 32 random bytes. */
export function makeCodeVerifier(): string {
  const bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  return base64Url(bytes);
}

/** S256 challenge for a verifier. */
export async function codeChallengeFor(verifier: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64Url(new Uint8Array(digest));
}

function isLocalHost(host: string): boolean {
  const name = host.replace(/:\d+$/, "").toLowerCase();
  return name === "localhost" || name === "127.0.0.1" || name === "[::1]";
}

/**
 * Where the OAuth round trip runs. The verifier cookie only comes back to the origin that set
 * it, so the start and the callback must be on the same origin, and that origin's callback URL
 * must be on the Supabase Redirect URLs allow list. In production that is always SITE_URL
 * (https://callwise.in); local development (localhost) keeps its own origin.
 *
 * Returns the origin to use and whether the browser must first be sent there (for example a
 * visitor on http://<server-ip> or www.callwise.in).
 */
export function resolveOAuthOrigin(
  requestOrigin: string,
  siteUrl: string,
  isProduction: boolean
): { origin: string; mustRedirect: boolean } {
  const site = siteUrl.replace(/\/+$/, "");
  let host = "";
  try {
    host = new URL(requestOrigin).host;
  } catch {
    return { origin: site, mustRedirect: true };
  }
  if (!isProduction && isLocalHost(host)) {
    return { origin: requestOrigin.replace(/\/+$/, ""), mustRedirect: false };
  }
  const same = requestOrigin.replace(/\/+$/, "").toLowerCase() === site.toLowerCase();
  return { origin: site, mustRedirect: !same };
}

/** Supabase authorize URL for the Google provider with a PKCE challenge. */
export function buildAuthorizeUrl(supabaseUrl: string, redirectTo: string, codeChallenge: string): string {
  const params = new URLSearchParams({
    provider: "google",
    redirect_to: redirectTo,
    code_challenge: codeChallenge,
    code_challenge_method: "s256",
    // Always show Google's account chooser so people with several accounts can pick one.
    prompt: "select_account",
  });
  return `${supabaseUrl.replace(/\/+$/, "")}/auth/v1/authorize?${params.toString()}`;
}

/** Workspace name typed on the sign-up form, carried through the Google round trip. */
export function cleanWorkspaceName(value: unknown): string {
  if (typeof value !== "string") return "";
  // Printable text only, trimmed and capped like the password sign-up form (255).
  return value.replace(/[\u0000-\u001f\u007f]/g, " ").replace(/\s+/g, " ").trim().slice(0, 255);
}

/**
 * Short, readable message for the login page when the Google round trip fails.
 * Supabase sends error + error_description; never echo arbitrary long text back.
 */
export function oauthErrorMessage(error: string | null, description: string | null): string {
  const text = (description || error || "").replace(/\+/g, " ").trim();
  if (!text) return "Google sign-in did not complete. Please try again.";
  if (/access_denied/i.test(error || "")) return "Google sign-in was cancelled.";
  return `Google sign-in failed: ${text.slice(0, 160)}`;
}

/** Set-Cookie value for one of the short-lived OAuth cookies (Max-Age 0 clears it). */
export function oauthCookie(name: string, value: string, secure: boolean, maxAge = OAUTH_COOKIE_MAX_AGE): string {
  return [
    `${name}=${encodeURIComponent(value)}`,
    `Path=${OAUTH_CALLBACK_PATH}`,
    "HttpOnly",
    "SameSite=Lax", // the callback is a top-level GET navigation from Supabase, so Lax is sent
    ...(secure ? ["Secure"] : []),
    `Max-Age=${maxAge}`,
  ].join("; ");
}

import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL } from "@/lib/server/supabaseConfig";
import { SITE_URL, isSecureRequest } from "@/lib/server/authSession";
import {
  OAUTH_CALLBACK_PATH,
  OAUTH_VERIFIER_COOKIE,
  OAUTH_WORKSPACE_COOKIE,
  buildAuthorizeUrl,
  cleanWorkspaceName,
  codeChallengeFor,
  makeCodeVerifier,
  oauthCookie,
  resolveOAuthOrigin,
} from "@/lib/server/googleOAuth";

export const dynamic = "force-dynamic";

/** Origin the browser used, as seen through nginx / Cloudflare. */
function requestOrigin(req: NextRequest): string {
  const proto = (req.headers.get("x-forwarded-proto") || req.nextUrl.protocol.replace(":", ""))
    .split(",")[0]
    .trim();
  const host = (req.headers.get("x-forwarded-host") || req.headers.get("host") || req.nextUrl.host)
    .split(",")[0]
    .trim();
  return `${proto}://${host}`;
}

/**
 * Start "Continue with Google": a plain link (GET), so no CSRF token is involved. It only
 * redirects to Supabase; nothing is created until the signed callback comes back.
 * Optional ?workspace=<name> carries the workspace name typed on the sign-up form.
 */
export async function GET(req: NextRequest) {
  const { origin, mustRedirect } = resolveOAuthOrigin(
    requestOrigin(req),
    SITE_URL,
    process.env.NODE_ENV === "production"
  );
  const workspace = cleanWorkspaceName(req.nextUrl.searchParams.get("workspace"));

  if (mustRedirect) {
    // Keep the whole round trip on the canonical site so the verifier cookie comes back.
    const target = new URL("/api/auth/google", origin);
    if (workspace) target.searchParams.set("workspace", workspace);
    return NextResponse.redirect(target, 302);
  }

  const verifier = makeCodeVerifier();
  const challenge = await codeChallengeFor(verifier);
  const authorizeUrl = buildAuthorizeUrl(SUPABASE_URL, `${origin}${OAUTH_CALLBACK_PATH}`, challenge);

  const secure = origin.startsWith("https://") || isSecureRequest(req);
  const response = NextResponse.redirect(authorizeUrl, 302);
  response.headers.set("Cache-Control", "no-store");
  response.headers.append("Set-Cookie", oauthCookie(OAUTH_VERIFIER_COOKIE, verifier, secure));
  response.headers.append(
    "Set-Cookie",
    workspace ? oauthCookie(OAUTH_WORKSPACE_COOKIE, workspace, secure) : oauthCookie(OAUTH_WORKSPACE_COOKIE, "", secure, 0)
  );
  return response;
}

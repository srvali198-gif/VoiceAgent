import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { ensureWorkspace, isSecureRequest, sessionCookies } from "@/lib/server/authSession";
import {
  OAUTH_VERIFIER_COOKIE,
  OAUTH_WORKSPACE_COOKIE,
  cleanWorkspaceName,
  oauthCookie,
  oauthErrorMessage,
} from "@/lib/server/googleOAuth";

export const dynamic = "force-dynamic";

/** Relative redirect: the browser stays on whatever origin it is on (callwise.in or localhost). */
function redirectTo(path: string, secure: boolean, extraCookies: string[] = []): NextResponse {
  const response = new NextResponse(null, { status: 303, headers: { Location: path, "Cache-Control": "no-store" } });
  // The one-time OAuth cookies are spent either way.
  response.headers.append("Set-Cookie", oauthCookie(OAUTH_VERIFIER_COOKIE, "", secure, 0));
  response.headers.append("Set-Cookie", oauthCookie(OAUTH_WORKSPACE_COOKIE, "", secure, 0));
  for (const cookie of extraCookies) response.headers.append("Set-Cookie", cookie);
  return response;
}

function failed(message: string, secure: boolean): NextResponse {
  return redirectTo(`/login?auth_error=${encodeURIComponent(message)}`, secure);
}

/**
 * Supabase sends the browser here after Google: ?code=... on success, ?error=... otherwise.
 * The code is useless without the verifier cookie this browser got in /api/auth/google, so a
 * code stolen from a URL or log cannot be redeemed elsewhere.
 */
export async function GET(req: NextRequest) {
  const secure = isSecureRequest(req);
  const params = req.nextUrl.searchParams;

  const error = params.get("error");
  if (error) {
    return failed(oauthErrorMessage(error, params.get("error_description")), secure);
  }

  const code = params.get("code");
  const verifier = req.cookies.get(OAUTH_VERIFIER_COOKIE)?.value;
  if (!code || !verifier) {
    return failed("Google sign-in expired or was opened in another browser. Please try again.", secure);
  }

  try {
    const res = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=pkce`, {
      method: "POST",
      headers: { "Content-Type": "application/json", apikey: SUPABASE_ANON_KEY },
      body: JSON.stringify({ auth_code: code, code_verifier: decodeURIComponent(verifier) }),
      cache: "no-store",
    });
    const data = await res.json().catch(() => null);
    if (!res.ok || !data?.access_token || !data?.user) {
      console.warn(`[auth] Google code exchange failed: Supabase answered ${res.status}`);
      return failed("Google sign-in could not be completed. Please try again.", secure);
    }

    // New Google user: create their own workspace (owner + trial). Existing users keep theirs.
    const workspace = cleanWorkspaceName(decodeURIComponent(req.cookies.get(OAUTH_WORKSPACE_COOKIE)?.value || ""));
    await ensureWorkspace(data.access_token, data.user, workspace);

    return redirectTo(
      "/dashboard",
      secure,
      sessionCookies(data.access_token, data.refresh_token, data.expires_in, secure)
    );
  } catch (err) {
    console.warn("[auth] Google callback error:", err instanceof Error ? err.message : "unknown error");
    return failed("Google sign-in could not be completed. Please try again.", secure);
  }
}

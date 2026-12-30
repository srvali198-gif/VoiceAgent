import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { isSecureRequest } from "@/lib/server/authSession";

function validateCsrf(req: NextRequest): boolean {
  const host = req.headers.get("x-forwarded-host") || req.headers.get("host") || "";
  const rawHost = req.headers.get("host") || "";
  const origin = req.headers.get("origin");
  const referer = req.headers.get("referer");

  if (origin) {
    try {
      const originHost = new URL(origin).host;
      if (originHost === host || originHost === rawHost) return true;
    } catch {
      return false;
    }
  }

  if (referer) {
    try {
      const refererHost = new URL(referer).host;
      if (refererHost === host || refererHost === rawHost) return true;
    } catch {
      return false;
    }
  }

  if (process.env.NODE_ENV !== "production" && (host.includes("localhost") || rawHost.includes("localhost"))) {
    return true;
  }

  return false;
}

export async function POST(req: NextRequest) {
  if (!validateCsrf(req)) {
    return NextResponse.json(
      { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
      { status: 403 }
    );
  }

  const sessionToken = req.cookies.get("swaram_session")?.value;

  // Revoke session in GoTrue if available
  if (sessionToken) {
    try {
      await fetch(`${SUPABASE_URL}/auth/v1/logout`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          apikey: SUPABASE_ANON_KEY,
          Authorization: `Bearer ${sessionToken}`,
        },
      });
    } catch {
      // Non-blocking logout error
    }
  }

  // Secure only when the browser came in over HTTPS: browsers drop Secure cookies on plain http.
  const isSecure = isSecureRequest(req);

  const clearSessionCookie = [
    "swaram_session=",
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
    "Max-Age=0",
    ...(isSecure ? ["Secure"] : []),
  ].join("; ");

  const clearRefreshCookie = [
    "swaram_refresh=",
    "Path=/",
    "HttpOnly",
    "SameSite=Lax",
    "Max-Age=0",
    ...(isSecure ? ["Secure"] : []),
  ].join("; ");

  const response = NextResponse.json({
    success: true,
    message: "Logged out successfully",
  });

  response.headers.append("Set-Cookie", clearSessionCookie);
  response.headers.append("Set-Cookie", clearRefreshCookie);

  return response;
}

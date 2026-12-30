import { NextRequest, NextResponse } from "next/server";
import { PREVIEW_ENABLED, previewUser } from "@/lib/preview/mockBackend";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { isSecureRequest } from "@/lib/server/authSession";

const BACKEND_INTERNAL_URL =
  process.env.BACKEND_INTERNAL_URL ||
  process.env.INTERNAL_API_BASE_URL ||
  "http://edu-voice-ai-backend:8000/api/v1";

async function refreshAccessToken(
  refreshToken: string
): Promise<{ accessToken: string; newRefreshToken: string } | null> {
  try {
    const refreshUrl = `${SUPABASE_URL}/auth/v1/token?grant_type=refresh_token`;
    const res = await fetch(refreshUrl, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        apikey: SUPABASE_ANON_KEY,
      },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });

    if (!res.ok) return null;
    const data = await res.json();
    if (data.access_token) {
      return {
        accessToken: data.access_token,
        newRefreshToken: data.refresh_token || refreshToken,
      };
    }
  } catch {
    // refresh failed
  }
  return null;
}

export async function GET(req: NextRequest) {
  // Local UI preview only (UI_PREVIEW_MOCK=true in .env.local, never in production builds).
  if (PREVIEW_ENABLED) {
    return NextResponse.json({ authenticated: true, user: previewUser });
  }

  let sessionToken = req.cookies.get("swaram_session")?.value || null;
  if (!sessionToken) {
    const authHeader = req.headers.get("authorization");
    if (authHeader && authHeader.toLowerCase().startsWith("bearer ")) {
      sessionToken = authHeader.substring(7).trim();
    }
  }
  const refreshToken = req.cookies.get("swaram_refresh")?.value || null;
  let newCookiesToSet: string[] = [];

  // Secure only when the browser came in over HTTPS: browsers drop Secure cookies on plain http.
  const isSecure = isSecureRequest(req);

  if (!sessionToken && refreshToken) {
    const refreshed = await refreshAccessToken(refreshToken);
    if (refreshed) {
      sessionToken = refreshed.accessToken;
      newCookiesToSet = [
        `swaram_session=${refreshed.accessToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600${isSecure ? "; Secure" : ""}`,
        `swaram_refresh=${refreshed.newRefreshToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000${isSecure ? "; Secure" : ""}`,
      ];
    }
  }

  if (!sessionToken) {
    return NextResponse.json({
      authenticated: false,
      user: null,
    });
  }

  // Verify session with Backend server-side to retrieve fresh user & org profile
  let user = null;
  try {
    const meUrl = `${BACKEND_INTERNAL_URL.replace(/\/+$/, "")}/me`;
    const meRes = await fetch(meUrl, {
      headers: {
        Authorization: `Bearer ${sessionToken}`,
        Accept: "application/json",
      },
    });

    if (meRes.ok) {
      const meData = await meRes.json();
      user = meData.data || meData;
    } else if (meRes.status === 401 && refreshToken && newCookiesToSet.length === 0) {
      // Token might have just expired on backend side
      const refreshed = await refreshAccessToken(refreshToken);
      if (refreshed) {
        sessionToken = refreshed.accessToken;
        newCookiesToSet = [
          `swaram_session=${refreshed.accessToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600${isSecure ? "; Secure" : ""}`,
          `swaram_refresh=${refreshed.newRefreshToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000${isSecure ? "; Secure" : ""}`,
        ];
        const retryRes = await fetch(meUrl, {
          headers: {
            Authorization: `Bearer ${sessionToken}`,
            Accept: "application/json",
          },
        });
        if (retryRes.ok) {
          const retryData = await retryRes.json();
          user = retryData.data || retryData;
        }
      }
    }
  } catch (err) {
    console.warn("[Session Route] Backend /me verification unreachable:", err);
  }

  const response = NextResponse.json({
    authenticated: !!sessionToken,
    user,
  });

  for (const cookie of newCookiesToSet) {
    response.headers.append("Set-Cookie", cookie);
  }

  return response;
}

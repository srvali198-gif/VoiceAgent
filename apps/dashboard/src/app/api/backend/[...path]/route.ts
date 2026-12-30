import { NextRequest, NextResponse } from "next/server";
import { PREVIEW_ENABLED, previewBackendResponse } from "@/lib/preview/mockBackend";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import { isSecureRequest } from "@/lib/server/authSession";

// Server-only internal backend URL (unreachable by browser, resolved within Docker network or local host)
const BACKEND_INTERNAL_URL =
  process.env.BACKEND_INTERNAL_URL ||
  process.env.INTERNAL_API_BASE_URL ||
  "http://127.0.0.1:8001/api/v1";

/**
 * Validate Origin / Referer for mutating HTTP requests to prevent CSRF.
 */
function validateCsrf(req: NextRequest): boolean {
  const method = req.method.toUpperCase();
  if (["GET", "HEAD", "OPTIONS"].includes(method)) {
    return true;
  }

  // Carrier status webhooks do not use browser cookies and authenticate via HMAC/token in Backend
  if (req.nextUrl.pathname.endsWith("/callbacks/exotel-status-webhook")) {
    return true;
  }

  const host = req.headers.get("host") || "";
  const origin = req.headers.get("origin");
  const referer = req.headers.get("referer");

  if (origin) {
    try {
      const originHost = new URL(origin).host;
      if (originHost === host) return true;
    } catch {
      return false;
    }
  }

  if (referer) {
    try {
      const refererHost = new URL(referer).host;
      if (refererHost === host) return true;
    } catch {
      return false;
    }
  }

  // Same-origin browser requests in modern browsers include Origin or Referer.
  // In development environments without Origin (e.g. CLI tests), allow if host is localhost.
  if (process.env.NODE_ENV !== "production" && host.includes("localhost")) {
    return true;
  }

  return false;
}

/**
 * Refresh an expired session token using Supabase GoTrue Auth service.
 */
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

    if (!res.ok) {
      return null;
    }

    const data = await res.json();
    if (data.access_token) {
      return {
        accessToken: data.access_token,
        newRefreshToken: data.refresh_token || refreshToken,
      };
    }
  } catch (err) {
    console.warn("[BFF Proxy] Token refresh exception:", err);
  }
  return null;
}

/**
 * Core BFF Proxy Handler
 */
async function handleProxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  // 1. CSRF Protection for state mutations
  if (!validateCsrf(req)) {
    return NextResponse.json(
      { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
      { status: 403 }
    );
  }

  // 2. Resolve destination path
  const { path } = await context.params;
  const pathSegment = Array.isArray(path) ? path.join("/") : path;
  const searchParams = req.nextUrl.search;

  // Local UI preview only (UI_PREVIEW_MOCK=true in .env.local, never in production builds): sample data,
  // the real backend is never contacted.
  if (PREVIEW_ENABLED) {
    const preview = previewBackendResponse(pathSegment, req.method.toUpperCase());
    if (preview) return preview;
    return NextResponse.json({ success: true, data: [], meta: { total: 0, page: 1, page_size: 50, total_pages: 0 } });
  }

  // Defensive normalization: strip redundant leading api/v1 or v1 when BACKEND_INTERNAL_URL already terminates with /api/v1
  let normalizedPath = pathSegment;
  const backendBase = BACKEND_INTERNAL_URL.replace(/\/+$/, "");
  if (backendBase.endsWith("/api/v1")) {
    normalizedPath = normalizedPath.replace(/^(?:api\/v1|v1)\/?/, "");
  } else if (backendBase.endsWith("/v1")) {
    normalizedPath = normalizedPath.replace(/^v1\/?/, "");
  }

  const targetUrl = normalizedPath
    ? `${backendBase}/${normalizedPath}${searchParams}`
    : `${backendBase}${searchParams}`;

  // 3. Extract HttpOnly session cookie
  let sessionToken = req.cookies.get("swaram_session")?.value || null;
  const refreshToken = req.cookies.get("swaram_refresh")?.value || null;
  let newCookiesToSet: string[] = [];

  // Secure only when the browser came in over HTTPS: browsers drop Secure cookies on plain http.
  const isSecure = isSecureRequest(req);

  // If no session token but refresh token exists, attempt refresh before dispatching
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

  // 4. Construct upstream request headers
  const forwardHeaders: Record<string, string> = {};

  // Preserve Accept header if sent by browser (e.g. audio/mpeg, */*), otherwise default to application/json
  const clientAccept = req.headers.get("accept");
  if (clientAccept) {
    forwardHeaders["Accept"] = clientAccept;
  } else {
    forwardHeaders["Accept"] = "application/json";
  }

  // Forward Range header for audio seeking / byte range requests (RFC 7233)
  const clientRange = req.headers.get("range");
  if (clientRange) {
    forwardHeaders["Range"] = clientRange;
  }

  if (sessionToken) {
    forwardHeaders["Authorization"] = `Bearer ${sessionToken}`;
  }

  const clientOrgId = req.headers.get("x-organization-id");
  if (clientOrgId) {
    forwardHeaders["X-Organization-Id"] = clientOrgId;
  }

  const contentType = req.headers.get("content-type");
  if (contentType) {
    forwardHeaders["Content-Type"] = contentType;
  }

  // 5. Read body for non-GET/HEAD methods
  let bodyBuffer: ArrayBuffer | undefined = undefined;
  if (!["GET", "HEAD"].includes(req.method.toUpperCase())) {
    const rawBody = await req.arrayBuffer();
    if (rawBody && rawBody.byteLength > 0) {
      bodyBuffer = rawBody;
    }
  }

  // 6. Dispatch upstream request to internal Backend
  let upstreamRes: Response;
  try {
    upstreamRes = await fetch(targetUrl, {
      method: req.method,
      headers: forwardHeaders,
      body: bodyBuffer,
    });
  } catch (err: unknown) {
    const errMessage = err instanceof Error ? err.message : "Internal backend unreachable";
    return NextResponse.json(
      {
        success: false,
        message: `Upstream service error: ${errMessage}`,
        code: "BACKEND_UNAVAILABLE",
      },
      { status: 502 }
    );
  }

  // 7. Check if 401 Unauthorized occurs and we have a refresh token to try once
  if (upstreamRes.status === 401 && refreshToken && newCookiesToSet.length === 0) {
    const refreshed = await refreshAccessToken(refreshToken);
    if (refreshed) {
      sessionToken = refreshed.accessToken;
      forwardHeaders["Authorization"] = `Bearer ${sessionToken}`;
      newCookiesToSet = [
        `swaram_session=${refreshed.accessToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=3600${isSecure ? "; Secure" : ""}`,
        `swaram_refresh=${refreshed.newRefreshToken}; Path=/; HttpOnly; SameSite=Lax; Max-Age=2592000${isSecure ? "; Secure" : ""}`,
      ];
      // Retry request once with renewed token
      try {
        upstreamRes = await fetch(targetUrl, {
          method: req.method,
          headers: forwardHeaders,
          body: bodyBuffer,
        });
      } catch {
        // Fall back to original response if retry fails
      }
    }
  }

  // 8. Stream response back to client
  // Forward critical streaming, audio, and byte-range headers
  const clientResponseHeaders = new Headers();
  const headersToForward = [
    "content-type",
    "content-length",
    "content-range",
    "accept-ranges",
    "content-disposition",
    "etag",
    "last-modified",
    "cache-control",
  ];

  for (const headerName of headersToForward) {
    const headerVal = upstreamRes.headers.get(headerName);
    if (headerVal !== null) {
      clientResponseHeaders.set(headerName, headerVal);
    }
  }

  // Pass upstreamRes.body directly as a ReadableStream to stream binary audio without full memory buffering
  const response = new NextResponse(upstreamRes.body, {
    status: upstreamRes.status,
    headers: clientResponseHeaders,
  });

  // Attach refreshed cookies if any
  for (const cookieHeader of newCookiesToSet) {
    response.headers.append("Set-Cookie", cookieHeader);
  }

  return response;
}

export async function GET(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(req, context);
}

export async function POST(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(req, context);
}

export async function PUT(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(req, context);
}

export async function PATCH(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(req, context);
}

export async function DELETE(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> }
) {
  return handleProxy(req, context);
}


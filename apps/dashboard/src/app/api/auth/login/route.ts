import { NextRequest, NextResponse } from "next/server";
import { SUPABASE_URL, SUPABASE_ANON_KEY } from "@/lib/server/supabaseConfig";
import {
  ensureWorkspace,
  isSecureRequest,
  sessionCookies,
  supabaseErrorMessage,
  validateCsrf,
} from "@/lib/server/authSession";

export async function POST(req: NextRequest) {
  try {
    if (!validateCsrf(req)) {
      return NextResponse.json(
        { success: false, message: "CSRF validation failed: cross-origin mutation prohibited." },
        { status: 403 }
      );
    }

    const body = await req.json();
    const { email, password } = body;

    if (!email || typeof email !== "string") {
      return NextResponse.json(
        { success: false, message: "Valid email is required." },
        { status: 400 }
      );
    }

    if (!password || typeof password !== "string") {
      return NextResponse.json(
        { success: false, message: "Password is required." },
        { status: 400 }
      );
    }

    // Authenticate through configured Supabase Auth GoTrue service
    const res = await fetch(`${SUPABASE_URL}/auth/v1/token?grant_type=password`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        apikey: SUPABASE_ANON_KEY,
      },
      body: JSON.stringify({ email: email.trim().toLowerCase(), password }),
    });

    const data = await res.json();

    if (!res.ok) {
      const code = typeof data?.error_code === "string" ? data.error_code : "";
      const message =
        code === "email_not_confirmed"
          ? "Please confirm your email first: open the link we sent you, then log in."
          : supabaseErrorMessage(data, "Authentication failed. Please verify your credentials.");
      return NextResponse.json({ success: false, message }, { status: res.status === 400 ? 401 : res.status });
    }

    const user = data.user;

    // First login after sign-up: create the workspace named on the sign-up form.
    await ensureWorkspace(data.access_token, user);

    // Pure user identity in JSON — ZERO access/refresh tokens in browser JavaScript
    const response = NextResponse.json({
      success: true,
      user: {
        id: user.id,
        email: user.email,
        user_metadata: user.user_metadata || {},
      },
    });

    for (const cookie of sessionCookies(data.access_token, data.refresh_token, data.expires_in, isSecureRequest(req))) {
      response.headers.append("Set-Cookie", cookie);
    }

    return response;
  } catch (err: unknown) {
    const message = err instanceof Error ? err.message : "Internal authentication error";
    return NextResponse.json(
      { success: false, message },
      { status: 500 }
    );
  }
}
